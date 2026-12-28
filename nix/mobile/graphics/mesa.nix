# Mesa for the phone: nixpkgs' version with the drivers a phone or its test VM can use, and support for the Mali-G710.
#
# mali-g710.patch: Mesa has the GPU's drivers but no entry for this model, so it refuses the GPU and everything is drawn
# by the CPU. Mesa's main branch has the same line; drop the patch when nixpkgs' Mesa includes it (it stops applying).
# exportable-images.patch: without it a GTK 4 app that shares a picture between OpenGL and Vulkan can crash on panthor.
{ mesa }:

(mesa.override {
  galliumDrivers = [ "panfrost" "zink" "virgl" "llvmpipe" "softpipe" ];
  vulkanDrivers = [ "panfrost" "swrast" ];
  vulkanLayers = [ "device-select" ];
}).overrideAttrs (old: {
  patches = old.patches ++ [ ./mali-g710.patch ./exportable-images.patch ];
  # drm-shim stands in for a GPU's kernel driver, for the check in nix/mobile/tests/graphics.nix.
  mesonFlags = map (flag: if flag == "-Dtools=asahi,panfrost" then "-Dtools=drm-shim,panfrost" else flag) old.mesonFlags;
  # Nothing here builds the Direct3D converter that fills this output.
  postInstall = old.postInstall + ''
    moveToOutput "lib/lib*_noop_drm_shim.so" $cross_tools
    mkdir -p $spirv2dxil
  '';
})
