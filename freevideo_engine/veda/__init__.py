"""Veda's block-sparse attention: tiling, tile plans, predictor and selection rules, with a Triton INT8 kernel.

From Veda-on-ComfyUI, commit 67e4eb5541b648555563144401ebaba832bd73ec (MIT, licenses/Veda-MIT.txt): bundle, plans,
predictor, selection and tiling as they are; layout and engine reduced to one generated video and to the heads that the
caller computes; kernel with the two entries the engine calls. The kernel derives from SageAttention 1.0.6
(BSD-3-Clause, licenses/SageAttention-1.0.6-BSD-3-Clause.txt)."""
