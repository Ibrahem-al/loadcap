{
  description = "Queue for heavy commands from parallel AI coding agents";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "aarch64-darwin" ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
      version = builtins.head (builtins.match ".*__version__ = \"([^\"]+)\".*" (builtins.readFile ./loadcap/__init__.py));
    in
    {
      packages = forAll (pkgs:
        let
          module = pkgs.python3Packages.buildPythonPackage {
            pname = "loadcap";
            inherit version;
            pyproject = true;
            src = self;
            build-system = [ pkgs.python3Packages.hatchling ];
            dependencies = with pkgs.python3Packages; [ fastapi psutil uvicorn ];
            pythonImportsCheck = [ "loadcap.app" ];
            # The usual wrapper puts this Python first in PATH, and `loadcap run -- python3 ...` would get it
            # instead of the user's own.
            dontWrapPythonPrograms = true;
          };
          # loadcap starts its coordinator with `sys.executable -m loadcap.server`, so it needs a Python that finds
          # loadcap. permitUserSite: otherwise PYTHONNOUSERSITE is set for the user's commands too.
          python = pkgs.python3.buildEnv.override { extraLibs = [ module ]; permitUserSite = true; };
        in
        {
          default = pkgs.runCommand "loadcap-${version}"
            { meta = { mainProgram = "loadcap"; license = with pkgs.lib.licenses; [ asl20 mit ]; }; }
            ''
              mkdir -p $out/bin
              ln -s ${python}/bin/loadcap ${python}/bin/loadcap-coordinator $out/bin/
            '';
        });
    };
}
