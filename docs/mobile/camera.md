# Cameras on the Pixel 7a

Nothing here has taken a picture on a phone yet.

| Lens | Sensor | Modes so far |
|---|---|---|
| Main, with autofocus | Sony IMX787 | 4624x3472, 4624x2608, 3840x2160, 2312x1736, 2312x1304, 1920x1080 |
| Ultrawide | Sony IMX712 | 4208x3072, 3840x2160, 2104x1536, 1920x1080 |
| Front | Sony IMX712 | 4208x3072, 3840x2160, 2104x1536, 1920x1080 |

3840x2160 and 1920x1080 are the middle of a bigger mode of Google's. The main camera's come from the 60 and 240 pictures a
second modes. The receiver is thought to drop data that arrives faster than about 400 MB/s within a line, so the driver
slows the big modes down: the main camera's 4624x3472 to about 17 pictures a second, its 3840x2160 to about 33 and its 1920x1080 to about 128, the
other two cameras' 4208x3072 to about 22. That figure comes from another phone with the same chip and still has to be
measured here.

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
