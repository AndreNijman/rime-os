# quickshell reads through every QML file of what it starts, each time. Three things in that took most of the time and
# aren't needed: asking the disk where a directory really is for each file in it, setting up OpenSSL for each checksum,
# and putting together again the text of files with no preprocessor lines.
{
  nixpkgs.overlays = [
    (_: prev: {
      quickshell = prev.quickshell.overrideAttrs (old: { patches = (old.patches or [ ]) ++ [ ./quicker-scan.patch ]; });
    })
  ];
}
