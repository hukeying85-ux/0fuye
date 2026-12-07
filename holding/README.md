# HELD jobs (display unstable on DESKTOP-IEUDGS5, 2026-12-07)

GPU jobs (comfy/video/comic) moved out of inbox/ so a recovering machine
does not start heavy GPU work before the display/GPU is confirmed healthy.
Held by the 4dd6f102 session under explicit user instruction ("restore my
desktop"). Fully reversible:

    git mv holding/<id>.json inbox/<id>.json

then commit + push. Nothing is deleted; git history keeps everything.
