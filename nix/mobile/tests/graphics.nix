# mobile-graphics: the phone's own OpenGL and Vulkan drivers accept the 7a's GPU. No GPU here: Mesa's drm-shim answers
# for panthor with the Mali-G710's id. That shows the drivers know the GPU, not that they draw correctly or fast on it.
{ pkgs, self }:

let
  phone = self.nixosConfigurations.rime-mobile.config;
  mesa = phone.hardware.graphics.package;
  unit = phone.systemd.units."rime-gpu.service".unit;
in
pkgs.runCommand "rime-mobile-graphics" { nativeBuildInputs = [ pkgs.mesa-demos pkgs.vulkan-tools ]; } ''
  export HOME=$NIX_BUILD_TOP XDG_RUNTIME_DIR=$NIX_BUILD_TOP
  export __EGL_VENDOR_LIBRARY_FILENAMES=${mesa}/share/glvnd/egl_vendor.d/50_mesa.json
  export VK_DRIVER_FILES=$(echo ${mesa}/share/vulkan/icd.d/panfrost_icd.*.json)
  shim=$(echo ${mesa.cross_tools}/lib/libpanfrost_noop_drm_shim.so)
  gpu() { LD_PRELOAD=$shim PAN_GPU_ID=$1 "''${@:2}"; }

  # The name panthor asks for, not compressed: whether the phone's kernel could unpack it isn't known here.
  [ -s ${phone.hardware.firmware}/lib/firmware/arm/mali/arch10.8/mali_csffw.bin ]

  # The session waits for the GPU, and starts without it if it never comes.
  grep -E '^Before=.*rime-phone\.service' ${unit}/rime-gpu.service
  [ -e ${phone.environment.etc."systemd/system".source}/rime-phone.service.wants/rime-gpu.service ]

  # What the 7a's GPU_ID register holds above its revision: architecture 10.8.6, product 2.
  gpu a862 eglinfo -B -p surfaceless > egl 2>&1 || { cat egl; exit 1; }
  grep -E 'OpenGL ES profile (renderer|version)' egl
  grep -E 'OpenGL ES profile renderer: Mali-G710 .*\(Panfrost\)' egl > /dev/null
  grep -E 'OpenGL ES profile version: OpenGL ES 3\.1 ' egl > /dev/null

  gpu a862 vulkaninfo --summary > vulkan 2>&1 || { cat vulkan; exit 1; }
  grep -E 'apiVersion|deviceName|driverInfo' vulkan
  grep -E 'deviceName += Mali-G710' vulkan > /dev/null

  # The stand-in decides nothing by itself: a GPU Mesa has never heard of is refused.
  if gpu a8f2 vulkaninfo --summary 2>/dev/null | grep 'deviceName += Mali'; then echo "FAIL: any id passes"; exit 1; fi
  touch $out
''
