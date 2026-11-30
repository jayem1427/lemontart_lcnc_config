# Meshes for the vise pictures

Binary STL, millimetres, z up.

| File | What | From |
|---|---|---|
| `h67_vise.stl` | Xindian H67 self-centering vise, body | Fusion "Save As Mesh" (2026-11-26). Clamp along mesh X, jaws along mesh Y |
| `h67_jaws.stl` | H67 jaws, both, as one mesh | Fusion "Save As Mesh". Exported upside down and in its own coordinates; `make_images.load()` places it |
| `block_123.stl` | 1-2-3 block, 25.4 x 76.2 x 50.8 mm, plain (no holes) | `make_meshes.py` |
| `zero_plate_52_standin.stl` | **Stand-in** for the 52 mm zero-point plate: a plain 130 x 130 x 25 mm slab | `make_meshes.py`. Not the real plate |

To use the real plate: in Fusion right-click the plate component, **Save As
Mesh**, STL (Binary), mm, and save it here as `zero_plate_52.stl` with its top
face at z = 0 and the vise position centred on the origin.
`make_zero_images.py` picks it up instead of the stand-in (and stops drawing
the four dark stud bores it adds to the stand-in).
