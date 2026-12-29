#!/usr/bin/env bash
# Rename artwork folders to match the folders Sonarr and Radarr created.
#
# 1. Look for the same show in the TV library, ignoring case, accents and
#    punctuation (the year must match), and use the library's exact name.
#    "Shameless (2011)" also matches "Shameless US (2011)" if nothing else does.
# 2. If the show isn't in the library, apply Sonarr's own naming rules for
#    "{Series CleanTitleWithoutYear} {(Series Year)}" with colons as dashes.
#
# Usage: matchfolders.sh [--dry-run] [folder]
#        matchfolders.sh [--dry-run] --movies [folder]
#        matchfolders.sh [--dry-run] --kometa [folder]
#
# --movies matches new movie artwork against the movie library instead. For
# movies not in the library, "Title - Sub" becomes "Title- Sub" as in Radarr.
#
# --kometa checks the existing Kometa folders instead. It only uses step 1,
# asks before renaming, never merges or deletes, ignores folders without a year
# (collections), does nothing if a TV drive is missing, and logs each rename.
set -euo pipefail

# Folders that directly contain show folders. Add new TV drives here.
LIBRARY=(
  "/Volumes/bay1/tv"
  "/Volumes/bay2/tv"
  "/Volumes/tv3"
  "/Volumes/tv4"
)

# Folders that contain letter folders (A, B, C...) with movie folders inside.
MOVIE_LIBRARY=(
  "/Volumes/movies"
  "/Volumes/bay2/movies"
)

KOMETA_TV="/Volumes/_docker_configs/kometa/config/assets/tv"
RENAME_LOG="$HOME/Library/Logs/plex-images-renames.log"

DRY_RUN=0
KOMETA=0
MOVIES=0
while [[ "${1:-}" == --* ]]; do
  case $1 in
    --dry-run) DRY_RUN=1 ;;
    --kometa)  KOMETA=1 ;;
    --movies)  MOVIES=1 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
  shift
done

if [[ $KOMETA -eq 1 && $MOVIES -eq 1 ]]; then
  echo "--kometa only supports TV" >&2
  exit 1
fi

if [[ $MOVIES -eq 1 ]]; then
  LIBRARY=("${MOVIE_LIBRARY[@]}")
  ROOT="${1:-$HOME/Downloads/_plex/movies}"
elif [[ $KOMETA -eq 1 ]]; then
  ROOT="${1:-$KOMETA_TV}"
else
  ROOT="${1:-$HOME/Downloads/_plex/tv}"
fi

if [[ ! -d "$ROOT" ]]; then
  echo "No folder to match: $ROOT"
  exit 0
fi

perl -MIO::Handle -MUnicode::Normalize -MEncode -e '
use strict;
use warnings;

my ($dry_run, $kometa, $movies, $log_file, $root, @library) = @ARGV;

# Names stay as raw bytes for file access and are decoded only to compare.
sub text { return NFC(decode("UTF-8", $_[0])) }

sub folders {
  my ($dir) = @_;
  opendir(my $dh, $dir) or return;
  my @names = grep { !/^\./ && -d "$dir/$_" } readdir $dh;
  closedir $dh;
  return sort @names;
}

sub key {
  my $s = NFKD($_[0]);
  $s =~ s/&/and/g;
  $s =~ s/[^\p{L}\p{N}]//g;
  return lc $s;
}

sub sonarr_name {
  my ($name) = @_;
  return $name unless $name =~ /^(.+) (\(\d{4}\))$/;
  my ($t, $year) = ($1, $2);
  my $q = "\x27";

  # The site cannot use a colon in a filename, so "Title: Sub" may arrive as
  # "Title- Sub" or "Title_ Sub". Sonarr drops a colon before a space.
  $t =~ s/(?<=\w)[-_:](?=\s)//g;

  # Sonarr CleanTitle
  $t =~ s/&/and/g;
  $t =~ s{/}{ }g;
  $t =~ s/(?<=\s)[,<>\\;:$q"|`\x{2019}~!?\@\$%^*\-_=](?=\s)|[$q`\x{2019}:?,](?=(?:(?:s|m|t|ve|ll|d|re)\s)|\s|$)|[()\[\]{}]//gi;
  $t = NFD($t);
  $t =~ s/\p{Mn}//g;
  $t = NFC($t);

  # Sonarr CleanFileName, then collapse repeated separators
  $t =~ s/:/-/g;
  $t =~ tr/\\?*/+!-/;
  $t =~ s/[<>|"]//g;
  $t =~ s/([- ._])\1+/$1/g;
  $t =~ s/^[ .]+| +$//g;
  return length $t ? "$t $year" : $name;
}

# The site writes "Title: Sub" as "Title - Sub"; Radarr writes "Title- Sub".
sub radarr_name {
  my ($name) = @_;
  $name =~ s/(?<=\S) - /- /g if $name =~ / \(\d{4}\)$/;
  return $name;
}

sub merge_or_rename {
  my ($from, $to) = @_;
  my @a = stat "$root/$from";
  my @b = stat "$root/$to";

  # Same inode means only the case differs on a case-insensitive disk.
  if (!@b || ($a[0] == $b[0] && $a[1] == $b[1])) {
    rename "$root/$from", "$root/$to" or die "Could not rename $from: $!\n";
    return;
  }

  opendir(my $dh, "$root/$from") or die "Could not read $from: $!\n";
  my @files = grep { $_ ne "." && $_ ne ".." && $_ ne ".DS_Store" } readdir $dh;
  closedir $dh;
  for my $f (@files) {
    my ($base, $ext) = $f =~ /^(.+?)(\.[^.]+)?$/;
    $ext = "" unless defined $ext;
    my ($new, $n) = ($f, 1);
    $new = $base . "_" . $n++ . $ext while -e "$root/$to/$new";
    rename "$root/$from/$f", "$root/$to/$new" or die "Could not move $f: $!\n";
  }
  unlink "$root/$from/.DS_Store";
  rmdir "$root/$from";
}

my (%exact, %by_key, %by_region, %by_title);
my $missing_drives = 0;
for my $dir (@library) {
  my @names = folders($dir);
  @names = map { folders("$dir/$_") } @names if $movies;
  if (!@names) {
    warn "WARNING: library not available: $dir\n";
    $missing_drives++;
  }
  for my $raw (@names) {
    my $name = text($raw);
    $exact{$name} = 1;
    $by_key{key($name)}{$name} = $raw;
    (my $no_region = $name) =~ s/ (?:US|UK|AU|Australia)(?= \(\d{4}\)$)//;
    $by_region{key($no_region)}{$name} = $raw if !$movies && $no_region ne $name;
    (my $title = $name) =~ s/ \(\d{4}\)$//;
    $by_title{key($title)}{$name} = $raw;
  }
}

sub library_matches {
  my ($name) = @_;
  return $by_key{key($name)} || $by_region{key($name)} || {};
}

sub check_kometa {
  if ($missing_drives) {
    warn "Skipping the Kometa folder check because a TV drive is missing\n";
    return 0;
  }

  my @all = folders($root);
  my %present = map { text($_) => 1 } @all;
  my (@plan, %wanted, @check);

  for my $raw (@all) {
    my $name = text($raw);
    next if $exact{$name} || $name !~ / \(\d{4}\)$/;

    my $found = library_matches($name);
    my @matches = sort keys %$found;
    if (@matches == 1) {
      push @plan, [$raw, $found->{$matches[0]}, $matches[0]];
      $wanted{$matches[0]}++;
    } elsif (@matches > 1) {
      push @check, "$raw matches: " . join(", ", map { $found->{$_} } @matches);
    } else {
      (my $title = $name) =~ s/ \(\d{4}\)$//;
      my $near = $by_title{key($title)} || {};
      push @check, "$raw has a different year from: "
        . join(", ", map { $near->{$_} } sort keys %$near) if %$near;
    }
  }

  my @rename;
  for my $p (@plan) {
    my ($from, $to, $to_text) = @$p;
    if ($present{$to_text}) {
      push @check, "$from should be $to, but that folder already exists";
    } elsif ($wanted{$to_text} > 1) {
      push @check, "$from should be $to, but so should another folder";
    } else {
      push @rename, [$from, $to];
    }
  }

  if (@check) {
    print "Kometa folders to check by hand (not changed):\n";
    print "  $_\n" for @check;
  }
  if (!@rename) {
    print "No Kometa folders need renaming\n";
    return 0;
  }

  printf "%d Kometa folder(s) need renaming:\n", scalar @rename;
  print "  $_->[0]  ->  $_->[1]\n" for @rename;
  return 0 if $dry_run;

  if (!-t STDIN) {
    print "Not running in a terminal, so nothing was renamed\n";
    return 0;
  }
  $| = 1;
  print "Rename these? [y/N] ";
  my $answer = <STDIN>;
  if (!defined $answer || $answer !~ /^\s*y(?:es)?\s*$/i) {
    print "Nothing was renamed\n";
    return 0;
  }

  open(my $log, ">>", $log_file)
    or die "Nothing was renamed, could not open the log $log_file: $!\n";
  $log->autoflush(1);

  my ($done, $failed) = (0, 0);
  for my $p (@rename) {
    my ($from, $to) = @$p;
    if (rename_folder($from, $to)) {
      my @t = localtime;
      printf $log "%04d-%02d-%02d %02d:%02d:%02d\t%s\t%s\t%s\n",
        $t[5] + 1900, $t[4] + 1, @t[3, 2, 1, 0], $root, $from, $to;
      $done++;
    } else {
      $failed++;
    }
  }
  print "Renamed $done Kometa folder(s), $failed failed. Log: $log_file\n";
  return $failed ? 1 : 0;
}

# Rename without ever replacing or merging into another folder.
sub rename_folder {
  my ($from, $to) = @_;
  my ($old, $new) = ("$root/$from", "$root/$to");

  if (!-e $new) {
    return 1 if rename $old, $new;
    warn "FAILED: $from: $!\n";
    return 0;
  }

  # The new name exists but was not in the folder listing, so the disk treats
  # both names as the same folder (for example only capitals differ).
  my $tmp = "$root/$to.renaming";
  if (-e $tmp) {
    warn "FAILED: $from: temporary folder already exists: $tmp\n";
    return 0;
  }
  if (!rename $old, $tmp) {
    warn "FAILED: $from: $!\n";
    return 0;
  }
  return 1 if !-e $new && rename $tmp, $new;
  my $error = $!;
  if (rename $tmp, $old) {
    warn "FAILED: $from: $error (original name restored)\n";
  } else {
    warn "FAILED: $from: $error. IT IS NOW NAMED: $tmp\n";
  }
  return 0;
}

exit check_kometa() if $kometa;

for my $raw (folders($root)) {
  my $name = text($raw);
  next if $exact{$name};
  if ($name !~ / \(\d{4}\)$/) {
    print "No year, treated as a collection: $raw\n";
    next;
  }

  my $found = library_matches($name);
  my @matches = sort keys %$found;
  my ($target, $why);
  if (@matches == 1) {
    ($target, $why) = ($found->{$matches[0]}, "matched library");
  } elsif (@matches > 1) {
    warn "CHECK: $raw matches several library folders, left as is\n";
    next;
  } else {
    ($target, $why) = $movies
      ? (encode("UTF-8", radarr_name($name)), "Radarr colon rule")
      : (encode("UTF-8", sonarr_name($name)), "Sonarr rules");
    (my $title = $name) =~ s/ \(\d{4}\)$//;
    my $near = $by_title{key($title)} || {};
    if (%$near) {
      warn "CHECK: $raw is not in the library, but this is: "
        . join(", ", map { $near->{$_} } sort keys %$near) . "\n";
    } else {
      print "Not in library: $raw\n";
    }
  }

  next if text($target) eq $name;
  print "$raw -> $target ($why)\n";
  merge_or_rename($raw, $target) unless $dry_run;
}
' "$DRY_RUN" "$KOMETA" "$MOVIES" "$RENAME_LOG" "$ROOT" "${LIBRARY[@]}"
