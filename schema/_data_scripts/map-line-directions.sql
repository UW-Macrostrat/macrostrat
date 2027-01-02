/** Hold the maps whose line direction is known to one rule: one-sided symbols go
  on the right of the digitizing direction, as in GeMS.

  Left-handed maps have their lines reversed, in staging too so that copying them
  again keeps the rule. Maps already flagged are skipped, so running this again
  doesn't turn lines back. It is one block so that a failure changes nothing.

  From December 2026: the ages of the units on each side of a sample of each map's
  faults (older rocks on a thrust's upper plate, younger ones on a normal fault's
  downthrown side) and, for a few thrust belts, the direction they are thrust in.
  Maps that lean neither way are left unknown. Alberta, `global2`, `az-peachsprings`
  and `mt-trumbull` were identified in March 2025. */
DO $$
DECLARE
  _map record;
  _staged regclass;
  _count integer;
BEGIN
  FOR _map IN
    SELECT source_id, slug, primary_line_table
    FROM maps.sources
    WHERE lines_oriented IS NULL
      AND slug IN (
        'alberta', 'bc-fernie', 'ca-funeralmtns', 'ca-providence-mtns', 'catalunya50k',
        'co-arkansa-riv', 'denver', 'france', 'germany', 'gmna', 'ireland-100k',
        'japan-fukuchiyama', 'japan-shimizu', 'ngs-west-virginia', 'nm-latir',
        'nm-vermejo', 'rockies', 'rockymountainnationalparkgeology', 'smokies',
        'spain', 'uk', 'ut-beaver', 'ut-dugway', 'ut-dutchjohn', 'ut-logan',
        'ut-ogden', 'ut-panguitch', 'ut-prommontorymtns', 'ut-provo', 'ut-tooele',
        'va-middletown', 'venezuela', 'wy-evanston', 'yukon'
      )
    ORDER BY source_id
    FOR UPDATE
  LOOP
    -- NGS maps share one staging table. Other maps have their own, where
    -- `source_id` is often unfilled.
    IF starts_with(_map.slug, 'ngs-') THEN
      UPDATE sources.ngs_lines SET geom = ST_Reverse(geom)
      WHERE source_id = _map.source_id;
    ELSE
      _staged = coalesce(
        to_regclass('sources.' || quote_ident(_map.primary_line_table)),
        to_regclass('sources.' || quote_ident(replace(_map.slug, '-', '_') || '_lines'))
      );
      IF _staged IS NULL THEN
        RAISE EXCEPTION USING MESSAGE = 'No staged lines found for ' || _map.slug;
      END IF;
      EXECUTE 'UPDATE ' || _staged || ' SET geom = ST_Reverse(geom)';
    END IF;

    GET DIAGNOSTICS _count = ROW_COUNT;
    IF _count = 0 THEN
      RAISE EXCEPTION USING MESSAGE = 'No staged lines reversed for ' || _map.slug;
    END IF;

    UPDATE maps.lines SET geom = ST_Reverse(geom) WHERE source_id = _map.source_id;
    UPDATE maps.sources SET lines_oriented = true WHERE source_id = _map.source_id;
  END LOOP;

  /* Thrusts and normal faults disagree, most often because every fault has its
     downthrown side on the right. To be fixed map by map. */
  UPDATE maps.sources SET lines_oriented = false
  WHERE lines_oriented IS NULL
    AND slug IN (
      'afghan', 'africa', 'ar-hotsprings-np', 'bigbend', 'ca-napa', 'co-ftcollins',
      'egdi-1m', 'glaciernationalparkgeology', 'lake-mead', 'newzealand',
      'newzealandq', 'ngs-new-hampshire', 'switzerland', 'tx-laredo', 'ut-stgeorge'
    );

  UPDATE maps.sources SET lines_oriented = true
  WHERE lines_oriented IS NULL
    AND slug IN (
      'ab-spray', 'ar-buffalo-nriver', 'ar-ponca', 'arizona-phoenixnorth',
      'arizona-southerntombrowncanyon', 'arizona-vulturemtnsplate2', 'az-fredonia',
      'az-mohave', 'az-peachsprings', 'az-prescott', 'bc-2017', 'bc-assini', 'bc-chinook',
      'bc-kananaskis', 'bc-redfern', 'bc-ware', 'ca-alameda', 'ca-carizoplain',
      'ca-death-valley-gwat', 'ca-los-angeles', 'ca-north-santabarb',
      'ca-northeastsanfran', 'ca-oakland', 'ca-sanberno', 'ca-santa-maria',
      'colombia', 'dane-co', 'dc-bedrock', 'global2', 'gumo', 'md-keedysville',
      'mt-trumbull', 'new-brunswick', 'newfoundland', 'nu-ellesmere', 'nu-mumiksaa',
      'nu-paquet', 'nv-beatty', 'saipan'
    );

  /* NGS follows GeMS. These two lean left, on too little evidence to say which
     way they go. */
  UPDATE maps.sources SET lines_oriented = true
  WHERE lines_oriented IS NULL
    AND starts_with(slug, 'ngs-')
    AND slug NOT IN ('ngs-idaho-precambrian', 'ngs-nevada')
    -- Compilations of these maps draw each member's own lines
    AND NOT EXISTS (
      SELECT 1 FROM map_bounds.compilation_member cm WHERE cm.compilation_id = sources.source_id
    );
END;
$$;
