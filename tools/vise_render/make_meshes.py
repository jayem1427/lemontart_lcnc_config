"""Write the modelled meshes the vise pictures use into meshes/.

    python3 make_meshes.py

block_123.stl               a plain 1-2-3 block, 25.4 x 50.8 x 76.2 mm
                            (x = 1 in, y = 3 in, z = 2 in; origin at the centre of its base)
zero_plate_52_standin.stl   a STAND-IN for the 52 mm zero-point plate: a plain
                            130 x 130 x 25 mm slab, origin at the centre of its top.
                            It is not Jon's plate. Replace it with the Fusion export
                            (save as meshes/zero_plate_52.stl, same origin, z up) and
                            make_zero_images.py will use that instead.

The H67 vise body and jaws in meshes/ are Fusion exports, not made here.
"""
import os

import render as r

HERE = os.path.dirname(os.path.abspath(__file__))
MESHES = os.path.join(HERE, "meshes")

BLOCK = (25.4, 76.2, 50.8)              # x, y, z
PLATE = (130.0, 130.0, 25.0)


def main():
    os.makedirs(MESHES, exist_ok=True)
    bx, by, bz = BLOCK
    r.save_stl(os.path.join(MESHES, "block_123.stl"),
               r.box(-bx / 2, -by / 2, 0, bx / 2, by / 2, bz), "1-2-3 block 25.4 x 76.2 x 50.8 mm")
    px, py, pz = PLATE
    r.save_stl(os.path.join(MESHES, "zero_plate_52_standin.stl"),
               r.box(-px / 2, -py / 2, -pz, px / 2, py / 2, 0), "STAND-IN zero-point plate, not the real part")
    print("wrote block_123.stl, zero_plate_52_standin.stl")


if __name__ == "__main__":
    main()
