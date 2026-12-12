# Round-3 masked inpaint pilot input

`wonky_cup_facealpha.png` is a lossless RGB copy of the selected native Krea2 candidate with an alpha channel added only to mark the caramel companion's pale face oval for masked inpainting. Transparent pixels indicate the edit area; opaque pixels preserve the source. No Krea2 output or original candidate is overwritten.

The desktop experiment uses `VAEEncodeForInpaint` with `grow_mask_by=8`. The job receipt records the prompt, mask source, and sampling settings.
