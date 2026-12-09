"""Group flagged pixels into single detections and return them as a plain table (no GIS packages needed)."""
import numpy as np
import pandas as pd
from scipy import ndimage

COLUMNS = ["x", "y", "n_pixels", "peak_db", "contrast_db", "approx_length_m"]


def mask_to_points(mask, db, transform, bg_mean=None, merge_dilate_px=2, min_pixels=3, max_pixels=2000):
    """One row per detection: x, y (map coordinates of the intensity-weighted centre), size and contrast."""
    grown = ndimage.binary_dilation(mask, iterations=merge_dilate_px) if merge_dilate_px > 0 else mask
    labels, _ = ndimage.label(grown, structure=np.ones((3, 3), dtype=int))
    res_m = abs(transform.a)

    rows = []
    for lab, sl in enumerate(ndimage.find_objects(labels), start=1):
        if sl is None:
            continue
        sub = (labels[sl] == lab) & mask[sl]
        n_px = int(sub.sum())
        if n_px < min_pixels or n_px > max_pixels:
            continue
        rr, cc = np.nonzero(sub)
        vals = db[sl][sub]
        w = 10.0 ** (vals / 10.0)                              # weight by linear intensity
        row = sl[0].start + float((rr * w).sum() / w.sum())
        col = sl[1].start + float((cc * w).sum() / w.sum())
        cx, cy = col + 0.5, row + 0.5                          # pixel centre
        x = transform.a * cx + transform.b * cy + transform.c
        y = transform.d * cx + transform.e * cy + transform.f
        peak = float(vals.max())
        r0, c0 = int(round(row)), int(round(col))
        contrast = np.nan
        if bg_mean is not None and np.isfinite(bg_mean[r0, c0]):
            contrast = peak - float(bg_mean[r0, c0])
        extent_px = max(int(np.ptp(rr)), int(np.ptp(cc))) + 1
        rows.append([x, y, n_px, peak, contrast, extent_px * res_m])

    df = pd.DataFrame(rows, columns=COLUMNS)
    df.insert(0, "detect_id", range(len(df)))
    return df