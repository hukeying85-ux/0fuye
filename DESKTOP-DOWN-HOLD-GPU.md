# DESKTOP DOWN - display flickering, do NOT queue GPU work

DESKTOP-IEUDGS5's display is flickering badly (2026-12-07 ~00:30 UTC) and the
machine has been silent 40h+. GPU jobs are HELD in holding/ (reversible,
nothing deleted) until the display/GPU is confirmed healthy.

- OK to queue: ping / selfcheck / deskdiag / deskfix (CPU-light diagnostics)
- DO NOT queue: video / comfy (render/ipadapter) / comic / gmx / pipeline
- The 4dd6f102 session holds + restores; ask the user if unclear.

Restore: git mv holding/<id>.json inbox/<id>.json && commit && push.
