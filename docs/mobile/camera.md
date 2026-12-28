# Cameras on the Pixel 7a

Nothing here has taken a picture on a phone yet.

| Lens | Sensor | Picture so far |
|---|---|---|
| Main, with autofocus | Sony IMX787 | 2312x1736 |
| Ultrawide | Sony IMX712 | 2104x1536 |
| Front | Sony IMX712 | 2104x1536 |

A frame goes from the sensor through the phone's camera receiver into memory as raw data. Google's image processor has
no Linux driver, so libcamera turns raw frames into pictures on the GPU.

- `nix/mobile/camera/libcamera.nix` is nixpkgs' libcamera 0.7.2 with OmaMobile's patches, fetched from a pinned commit.
- `nix/mobile/camera/pixel-7a-sensors.patch` adds the 7a's two sensors: how a gain setting maps to brightness, the black
  level and the picture tuning. All of it comes from similar sensors and still has to be measured on the phone.
- PipeWire uses this build, so browsers and video calls get the cameras through the usual permission question.
- One camera runs at a time.

The kernel keeps the cameras switched off until they have been tested. Their settings come from the phone's own factory
image (`nix/mobile/provision/README.md`) and are not in this repository.

`cam -l` lists the cameras.

When nixpkgs moves to another libcamera, the build stops with a message: take the matching patches from OmaMobile, or
drop them once they are in libcamera.
