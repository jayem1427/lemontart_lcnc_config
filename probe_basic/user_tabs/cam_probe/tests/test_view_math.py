import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), os.pardir))
import view_math as vm

def test_roundtrip():
    img, wid = (1920, 1080), (1100, 600)
    s, x0, y0 = vm.fit(img, wid)
    assert abs(s - 600 / 1080.0) < 1e-9 and y0 == 0 and x0 > 0
    for p in ((0, 0), (1920, 1080), (640, 333.3)):
        w = vm.to_widget(p, img, wid)
        q = vm.to_pixel(w, img, wid)
        assert abs(q[0] - p[0]) < 1e-6 and abs(q[1] - p[1]) < 1e-6
    assert vm.to_pixel((2, 300), img, wid) is None          # in the side bar
    assert vm.fit((0, 0), wid) == (1.0, 0.0, 0.0)

def test_rect_and_heights():
    assert vm.rect_corners((1, 2), (5, 9)) == [(1, 2), (5, 2), (5, 9), (1, 9)]
    g = vm.cluster_heights([-60.0, -30.01, -60.02, -30.0, -59.99])
    assert len(g) == 2 and sorted(g[0][1]) == [0, 2, 4] and abs(g[1][0] + 30.005) < 1e-9
    assert len(vm.cluster_heights([0.0, 1.0, 2.0])) == 3

if __name__ == "__main__":
    for k, v in sorted(globals().items()):
        if k.startswith("test_"):
            v(); print("ok", k)
