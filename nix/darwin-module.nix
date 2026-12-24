# nix-darwin module. In your flake:  imports = [ "${m6fan}/nix/darwin-module.nix" ];
# then  services.m6fan.enable = true;
# Start with monitorOnly = true (logs only, no fan writes). Set it to false
# once `sudo m6fan probe --write-test` has shown that fan writes work.
{ config, lib, pkgs, ... }:

let
  cfg = config.services.m6fan;
  pkg = pkgs.callPackage ./package.nix { };
in
{
  options.services.m6fan = {
    enable = lib.mkEnableOption "m6fan GPU-temperature fan control";
    monitorOnly = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Only log temperatures and fan speed; never write to the SMC.";
    };
    settings = lib.mkOption {
      type = lib.types.attrs;
      default = { };
      example = { write_method = "md"; gpu_sensors = [ "hid:GPU MTR Temp Sensor*" ]; };
      description = "Overrides of m6fan's defaults; see docs/CONFIG.md.";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ pkg ];
    environment.etc."m6fan/config.json".text = builtins.toJSON cfg.settings;
    launchd.daemons.m6fan.serviceConfig = {
      Label = "local.m6fan";
      ProgramArguments =
        [ "${pkg}/bin/m6fan" "--config" "/etc/m6fan/config.json" "daemon" ]
        ++ lib.optional cfg.monitorOnly "--monitor-only";
      RunAtLoad = true;
      KeepAlive = true;
      LowPriorityIO = true;
      StandardOutPath = "/var/log/m6fan.out.log";
      StandardErrorPath = "/var/log/m6fan.err.log";
    };
  };
}
