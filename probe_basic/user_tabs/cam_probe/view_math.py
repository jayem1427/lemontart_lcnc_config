"""Widget <-> image pixel mapping for the camera view (letterboxed, aspect kept).  No Qt."""


def fit(image_wh, widget_wh):
    """(scale, x0, y0): image pixel p is drawn at x0 + p * scale."""
    iw, ih = image_wh
    ww, wh = widget_wh
    if iw <= 0 or ih <= 0 or ww <= 0 or wh <= 0:
        return 1.0, 0.0, 0.0
    scale = min(ww / float(iw), wh / float(ih))
    return scale, (ww - iw * scale) / 2.0, (wh - ih * scale) / 2.0


def to_pixel(widget_xy, image_wh, widget_wh):
    """Image pixel under a widget point, or None if the point is in the letterbox bars."""
    scale, x0, y0 = fit(image_wh, widget_wh)
    px = (widget_xy[0] - x0) / scale
    py = (widget_xy[1] - y0) / scale
    if -0.5 <= px <= image_wh[0] + 0.5 and -0.5 <= py <= image_wh[1] + 0.5:
        return min(max(px, 0.0), float(image_wh[0])), min(max(py, 0.0), float(image_wh[1]))
    return None


def to_widget(pixel_xy, image_wh, widget_wh):
    scale, x0, y0 = fit(image_wh, widget_wh)
    return x0 + pixel_xy[0] * scale, y0 + pixel_xy[1] * scale


def rect_corners(p_a, p_b):
    """Four corner pixels of the axis-aligned box dragged from p_a to p_b."""
    (x0, y0), (x1, y1) = p_a, p_b
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def cluster_heights(values, tol=0.05):
    """Group head heights that are the same within tol.  Returns list of (mean, [indices])."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    groups = []
    for i in order:
        if groups and abs(values[i] - values[groups[-1][-1]]) <= tol:
            groups[-1].append(i)
        else:
            groups.append([i])
    return [(sum(values[i] for i in g) / len(g), g) for g in groups]
