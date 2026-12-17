"""cq1map (vendored, 0.1.0): the two modules of the cq1map library the viewer needs.

  acquisition  reading CQ1 run folders: field positions, Map records + record rule, tile metadata, projections
  pretty       the 'clean' display: top-hat haze removal, Gaussian, stain colours, legend sentence

Frame convention ("stage frame"): array pixel (row j, col i) <-> stage (x0 + i*s, y0 + j*s); stage x to the right, stage y DOWN the
rows. In this frame both Map tiles and Projection / MIP field tiles are flipped vertically ('flipud').
"""
__version__ = "0.1.0"
