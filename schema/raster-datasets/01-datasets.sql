/* A source of raster layers, such as ECM1's five grids. Defined here rather than
  in the raster_layers library because it cites macrostrat.refs. A dataset is a
  series; a new release updates it in place. */
CREATE TABLE raster_layers.dataset (
    slug text PRIMARY KEY,
    name text NOT NULL,
    description text,
    /** The release its layers are built from, e.g. `2023` or `v1.1-2025`. */
    release text,
    /** The source's landing page. */
    url text,
    license text,
    /** Further references, where a source has several, go in the description. */
    ref_id integer REFERENCES macrostrat.refs (id),
    created_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);

/** The dataset a layer comes from; keyed by layer, so at most one. */
CREATE TABLE raster_layers.dataset_layer (
    layer text PRIMARY KEY
        REFERENCES raster_layers.layer (slug) ON UPDATE CASCADE ON DELETE CASCADE,
    dataset text NOT NULL
        REFERENCES raster_layers.dataset (slug) ON UPDATE CASCADE ON DELETE CASCADE,
    /** Place in the dataset's sequence, set by its source: a stack's surfaces
      from the top down, for instance. Unplaced layers follow, by slug. */
    position integer
);

CREATE INDEX dataset_layer_dataset_idx ON raster_layers.dataset_layer (dataset);
