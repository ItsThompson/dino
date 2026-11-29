{ lib, stdenv, fetchurl, patchelf, glibc, pam }:
let
  sources = {
    x86_64-linux = {
      architecture = "amd64";
      sha256 = "423ddf52dcd9afdbac9e06beb93b6373d52f08db0fc6983a8aaf763110e2e072";
    };
    aarch64-linux = {
      architecture = "arm64";
      sha256 = "37908dc3e79386b05fcd2e26d1bcf3c28f34536fc816eb8126a9b9c65266f630";
    };
  };
  source = sources.${stdenv.hostPlatform.system};
in
stdenv.mkDerivation {
  pname = "rex";
  version = "preview25";
  src = fetchurl {
    url = "https://blob.superlogical.com/download/rex/preview/b070aae645f5cbfac65d65d031a8b712b2ebca36/rex-linux-${source.architecture}.tar.gz";
    inherit (source) sha256;
  };
  sourceRoot = ".";
  nativeBuildInputs = [ patchelf ];
  dontStrip = true;
  dontPatchELF = true;
  installPhase = ''
    runHook preInstall
    install -Dm755 rex "$out/bin/rex"
    # Set the RPATH first: the reverse order corrupts this prebuilt binary.
    patchelf --set-rpath "${lib.makeLibraryPath [ glibc pam ]}" "$out/bin/rex"
    patchelf --set-interpreter "${stdenv.cc.bintools.dynamicLinker}" "$out/bin/rex"
    runHook postInstall
  '';
  meta.platforms = [ "x86_64-linux" "aarch64-linux" ];
}
