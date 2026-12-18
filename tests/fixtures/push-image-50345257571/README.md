Layers 79-81 of two real images, cut from the registry manifests and configs
on 2026-12-18:

- `core.*`: the published core, `sha256:ebe6be8b49b136dc91a4e772ec20058ee9f9716e13604f0786310ee2d3d4a3af`.
- `built.*`: the base that main run 50345257571 (attempt 1) built on that core,
  `sha256:4a7545f37b2bf402f2a10bc58c14ed65c96e38a422667b84a32a8b42c951226c`.

Layer descriptors (digest, size, media type, zstd:chunked annotations) and
diff_ids are copied verbatim. Each config is reduced to its `rootfs`, so the
config digests are the fixture's own. Layer 80 (the middle one) has the same
diff_id in both and a different blob: 4348 bytes published, 4335 bytes built.
`tests/test-push-image.sh` replays the push of `built` against `core`.
