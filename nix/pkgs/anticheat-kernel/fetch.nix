# Selected RPMs out of one OCI image layer, fetched by the layer's digest (fixed-output).
#
# ghcr.io serves public blobs only with a bearer token (anonymous, from its token endpoint), so this cannot be a plain
# fetchurl. The download is checked against the layer digest before anything is extracted, and every extracted RPM
# against the sha256 in ./pin.nix, so the output hash only adds Nix's own check on top of both.
{
  lib,
  stdenvNoCC,
  curl,
  jq,
  gnutar,
  gzip,
  cacert,
}:

{
  name,
  repository,
  layer,
  rpms,
  outputHash,
}:

stdenvNoCC.mkDerivation {
  inherit name;
  nativeBuildInputs = [
    curl
    jq
    gnutar
    gzip
  ];
  SSL_CERT_FILE = "${cacert}/etc/ssl/certs/ca-bundle.crt";
  outputHashMode = "recursive";
  outputHashAlgo = "sha256";
  inherit outputHash;
  impureEnvVars = lib.fetchers.proxyImpureEnvVars;
  dontUnpack = true;
  dontFixup = true;
  buildPhase = ''
    runHook preBuild
    token=$(curl -fsS --retry 5 --retry-all-errors "https://ghcr.io/token?scope=repository:${repository}:pull" | jq -er .token)
    curl -fsSL --retry 5 --retry-all-errors -H "Authorization: Bearer $token" -o layer.tar.gz \
      "https://ghcr.io/v2/${repository}/blobs/${layer}"
    echo "${lib.removePrefix "sha256:" layer}  layer.tar.gz" | sha256sum -c
    tar -xzf layer.tar.gz ${lib.escapeShellArgs (builtins.attrNames rpms)}
    mkdir -p $out
    ${lib.concatStrings (
      lib.mapAttrsToList (path: sha: ''
        echo "${sha}  ${path}" | sha256sum -c
        mv ${lib.escapeShellArg path} $out/
      '') rpms
    )}
    runHook postBuild
  '';
}
