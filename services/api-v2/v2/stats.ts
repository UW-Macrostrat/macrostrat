var api = require("./api"),
  larkin = require("./larkin");

module.exports = async function (req, res, next) {
  if (Object.keys(req.query).length < 1) {
    return larkin.info(req, res, next);
  }

  // A materialized compilation holds copies of its members' polygons.
  const sql = `WITH map_totals AS (
      SELECT coalesce(sum(s.features), 0)::integer AS t_polys
      FROM maps.sources s
      WHERE s.is_finalized
        AND NOT EXISTS (
          SELECT 1
          FROM map_bounds.compilation_member cm
          JOIN maps.sources m ON m.source_id = cm.member_id
          WHERE cm.compilation_id = s.source_id
            AND m.is_finalized
        )
    )
    SELECT
      project_id,
      project,
      columns::integer,
      packages::integer,
      units::integer,
      pbdb_collections::integer,
      measurements::integer,
      t_polys
    FROM macrostrat.stats
    CROSS JOIN map_totals`;

  const format = api.acceptedFormats.standard[req.query.format]
    ? req.query.format
    : "json";

  try {
    const data = await larkin.queryPgAsync("burwell", sql, {});
    larkin.sendData(
      req,
      res,
      next,
      {
        format,
        bare: api.acceptedFormats.bare[req.query.format] ? true : false,
      },
      {
        data: data.rows,
      },
    );
  } catch (error) {
    larkin.error(req, res, next, error);
  }
};
