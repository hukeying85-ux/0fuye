# Round-3 masked inpaint pilot inputs

`wonky_cup_facealpha.png` is the original lossless RGB copy of the selected native Krea2 candidate with an alpha channel marking the face oval for masked inpainting. Transparent pixels indicate the edit area; opaque pixels preserve the source.

`wonky_cup_facealpha_tight.png` is a smaller, face-oval-only alpha mask. It covers the pale central oval and its dark nose/mouth while leaving the eyes, yellow cheeks, pottery scene, and all other illustration content opaque. Its soft edge is encoded in the alpha channel. The experiment sets `grow_mask_by=0` so the mask is not expanded beyond this boundary.

The desktop experiment uses `VAEEncodeForInpaint`. Model output is reviewed before acceptance; any delivery composite must be restored against the original outside the selected alpha mask. No candidate or original image is overwritten by the experiment.
