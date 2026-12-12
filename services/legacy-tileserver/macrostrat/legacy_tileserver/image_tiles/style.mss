/* Units are filled with their legend color. Their visible edges come from the
lines layer, which carries every contact between units since the compilation
build. Each unit is also stroked 1 px in its own color: anti-aliased neighbors
otherwise leave a hairline gap along every shared edge. */

.units[color="null"] {
  polygon-fill: #777777;
  line-color: #777777;
}

.units[color=null] {
  polygon-fill: #777777;
  line-color: #777777;
}

/* Water polygons are invisible */
.units[color=""] {
  polygon-comp-op: src-out;
  polygon-opacity: 0;
  line-width: 0;
}

/* This is new in version 2.0 of the tileserver (2023).
Instead of using an expensive XML style generation function
and filtering strategy as in v1, we now use a data-driven style
for coloring from the database. This decreases startup time and
average tile response times by a factor of ~10. */
.units {
  polygon-fill: [color];
  line-color: [color];
  line-width: 0.5;
}


/* Contacts are faint, so the map reads as fills with structures on top.
Widths are the same at every zoom and are halved by the renderer's scale
factor of 2: a line-width of 0.25 draws 0.5 px on a 512 px tile. Types
without a rule of their own (contacts, shorelines, map unit lines, internal
contacts and the like) take the first one. */
.lines {
  line-color: #444444;
  line-width: 0.25;
  line-join: round;
  line-cap: round;

  [type=~".*fault.*"],
  [type="shear zone"] {
    line-color: #7a1212;
    line-width: 0.5;
  }

  [type=~".*(anticline|syncline|monocline|fold|flexure).*"] {
    line-color: #5b2d8f;
    line-width: 0.4;
  }

  [type="dike"],
  [type="sill"],
  [type="vein"] {
    line-color: #6b4423;
    line-width: 0.3;
  }

  [type="moraine"],
  [type="glacial terminus"],
  [type="limit of significant glacial advance"] {
    line-color: #2c6e9b;
    line-width: 0.5;
    line-dasharray: 0.5, 1.5;
  }

  [type="lineament"] {
    line-width: 0.3;
    line-dasharray: 5, 2, 1, 2;
  }

  /* Marks on the map rather than features of the ground: where a source map
  ends, where its cross sections run, and the frames and section lines of the
  Geological Survey of Japan's 1:50,000 sheets. */
  [type="map boundary"],
  [type="line of section"],
  [type="map frame"],
  [type="cross-section"] {
    line-width: 0;
  }

  [zoom>16] {
    line-width: 0;
  }
}
