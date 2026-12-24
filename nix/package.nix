{ lib, stdenvNoCC, python3, makeWrapper }:

stdenvNoCC.mkDerivation {
  pname = "m6fan";
  version = "0.1.0";
  src = lib.cleanSourceWith {
    src = ./..;
    filter = path: type:
      let rel = lib.removePrefix (toString ./.. + "/") (toString path);
      in rel == "m6fan" || lib.hasPrefix "m6fan/" rel;
  };
  nativeBuildInputs = [ makeWrapper ];
  dontBuild = true;
  installPhase = ''
    mkdir -p $out/lib/m6fan $out/bin
    cp -r m6fan $out/lib/m6fan/
    makeWrapper ${python3}/bin/python3 $out/bin/m6fan \
      --add-flags "-m m6fan" --set PYTHONPATH $out/lib/m6fan
  '';
  meta = {
    description = "GPU-temperature fan control for the Mac mini (M6) with a TUI and JSONL logs";
    mainProgram = "m6fan";
    platforms = lib.platforms.darwin ++ lib.platforms.linux;
  };
}
