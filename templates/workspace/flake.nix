{
  description = "Dino workspace tools";

  inputs.nixpkgs.url = "https://channels.nixos.org/nixpkgs-unstable/nixexprs.tar.zst";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forSystems = nixpkgs.lib.genAttrs systems;
      toolsFor = system:
        let
          pkgs = import nixpkgs { inherit system; };
          rex = pkgs.callPackage ./rex.nix { };
        in
        {
          inherit pkgs;
          tools = with pkgs; [
            bashInteractive zsh coreutils findutils gnugrep gnused gawk
            git git-lfs gh openssh curl wget cacert
            nodejs_24 python3 uv pi-coding-agent rex
            gcc gnumake cmake ninja pkg-config
            jq ripgrep fd less which file unzip zip gnutar gzip xz
            procps psmisc util-linux tmux
          ];
        };
    in
    {
      packages = forSystems (system:
        let environment = toolsFor system;
        in {
          default = environment.pkgs.buildEnv {
            name = "dino-toolbox";
            paths = environment.tools;
          };
        });
      devShells = forSystems (system:
        let environment = toolsFor system;
        in {
          default = environment.pkgs.mkShell {
            packages = environment.tools;
          };
        });
    };
}
