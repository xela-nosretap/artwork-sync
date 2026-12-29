#!/usr/bin/env bash
set -euo pipefail

ROOT="${1:-$HOME/Downloads/Plex}"

if [[ ! -d "$ROOT" ]]; then
  echo "Folder not found: $ROOT" >&2
  exit 1
fi

perl -MFile::Find -MFile::Basename -MFile::Spec -e '
use strict;
use warnings;

my $root = shift @ARGV;
my @rules = (
  [qr/^(.*) \((\d\d\d\d)\) $/, "poster"],
  [qr/^(.*) Collection$/, "poster"],
  [qr/^(.*) \((\d\d\d\d)\)$/, "poster"],
  [qr/^(.*) - Season (\d)$/, q{Season0$2}],
  [qr/^(.*) - Season (\d\d)$/, q{Season$2}],
  [qr/^(.*) - Season (\d) - Backdrop$/, q{Season0$2_background}],
  [qr/^(.*) - Season (\d\d) - Backdrop$/, q{Season$2_background}],
  [qr/^(.*) - Specials - Backdrop$/, "Season00_background"],
  [qr/^(.*) - Specials/, "Season00"],
  [qr/^(.*) - [Ss](\d) [Ee](\d)$/, q{S0$2E0$3}],
  [qr/^(.*) - [Ss](\d) [Ee](\d\d)$/, q{S0$2E$3}],
  [qr/^(.*) - [Ss](\d\d) [Ee](\d)$/, q{S$2E0$3}],
  [qr/^(.*) - [Ss](\d\d) [Ee](\d\d)$/, q{S$2E$3}],
  [qr/^(.*) - Backdrop/, "background"],
  [qr/^(.*) - Logo$/, "logo"],
  [qr/^(.*) Collection $/, "poster"],
);

sub split_name {
  my ($filename) = @_;
  return ($filename, "") if $filename !~ /\A(.+?)(\.[^.]+)?\z/;
  return ($1, $2 // "");
}

find(
  {
    wanted => sub {
      return unless -f $_;

      my $path = $File::Find::name;
      my ($filename, $dir) = fileparse($path);
      my ($name, $ext) = split_name($filename);
      my $new_name = $name;

      for my $rule (@rules) {
        my ($find, $replace) = @$rule;
        next unless $new_name =~ $find;

        my $matched_name = $new_name;
        my @match_starts = @-;
        my @match_ends = @+;
        my $expanded = $replace;
        $expanded =~ s/\$(\d+)/
          defined $match_starts[$1]
            ? substr($matched_name, $match_starts[$1], $match_ends[$1] - $match_starts[$1])
            : ""
        /gex;
        $new_name = $expanded;
      }

      return if $new_name eq $name;

      my $new_filename = $new_name . $ext;
      my $new_path = File::Spec->catfile($dir, $new_filename);

      if (-e $new_path) {
        warn "Skipping, target exists: $path -> $new_path\n";
        return;
      }

      rename $path, $new_path
        or warn "Could not rename $path -> $new_path: $!\n";
      print "$path -> $new_path\n";
    },
    no_chdir => 1,
  },
  $root
);
' "$ROOT"
