/** Set `maps.sources.line_direction` for the maps where it is known.

  From December 2026: the ages of the units on each side of a sample of each map's
  faults (older rocks on a thrust's upper plate, younger ones on a normal fault's
  downthrown side) and, for a few thrust belts, the direction they are thrust in.
  Maps that lean neither way are left unknown.

  Only unknown maps are set, so running this again keeps corrections made since. */

UPDATE maps.sources SET line_direction = 'left-hand'
WHERE line_direction = 'unknown'
  AND slug IN (
    'bc-fernie', 'ca-funeralmtns', 'ca-providence-mtns', 'catalunya50k',
    'co-arkansa-riv', 'denver', 'france', 'germany', 'gmna', 'ireland-100k',
    'japan-fukuchiyama', 'japan-shimizu', 'ngs-west-virginia', 'nm-latir',
    'nm-vermejo', 'rockies', 'rockymountainnationalparkgeology', 'smokies', 'spain',
    'uk', 'ut-beaver', 'ut-dugway', 'ut-dutchjohn', 'ut-logan', 'ut-ogden',
    'ut-panguitch', 'ut-prommontorymtns', 'ut-provo', 'ut-tooele', 'va-middletown',
    'venezuela', 'wy-evanston', 'yukon'
  );

/* Thrusts and normal faults disagree, most often because every fault has its
   downthrown side on the right. */
UPDATE maps.sources SET line_direction = 'unreliable'
WHERE line_direction = 'unknown'
  AND slug IN (
    'afghan', 'africa', 'ar-hotsprings-np', 'bigbend', 'ca-napa', 'co-ftcollins',
    'egdi-1m', 'glaciernationalparkgeology', 'lake-mead', 'newzealand',
    'newzealandq', 'ngs-new-hampshire', 'switzerland', 'tx-laredo', 'ut-stgeorge'
  );

UPDATE maps.sources SET line_direction = 'right-hand'
WHERE line_direction = 'unknown'
  AND slug IN (
    'ab-spray', 'ar-buffalo-nriver', 'ar-ponca', 'arizona-phoenixnorth',
    'arizona-southerntombrowncanyon', 'arizona-vulturemtnsplate2', 'az-fredonia',
    'az-mohave', 'az-prescott', 'bc-2017', 'bc-assini', 'bc-chinook',
    'bc-kananaskis', 'bc-redfern', 'bc-ware', 'ca-alameda', 'ca-carizoplain',
    'ca-death-valley-gwat', 'ca-los-angeles', 'ca-north-santabarb',
    'ca-northeastsanfran', 'ca-oakland', 'ca-sanberno', 'ca-santa-maria',
    'colombia', 'dane-co', 'dc-bedrock', 'gumo', 'md-keedysville', 'new-brunswick',
    'newfoundland', 'nu-ellesmere', 'nu-mumiksaa', 'nu-paquet', 'nv-beatty',
    'saipan'
  );

/* Checked by eye in 2025. Alberta's lines were reversed along with setting this flag
   (map-line-orientations.py), so its direction can't be assumed without it. */
UPDATE maps.sources SET line_direction = 'right-hand'
WHERE line_direction = 'unknown'
  AND lines_oriented;

/* NGS follows the GeMS rule, symbols on the right. These two lean left, on
   too little evidence to say which way they go. */
UPDATE maps.sources SET line_direction = 'right-hand'
WHERE line_direction = 'unknown'
  AND starts_with(slug, 'ngs-')
  AND slug NOT IN ('ngs-idaho-precambrian', 'ngs-nevada')
  -- Compilations of these maps draw each member's own direction
  AND NOT EXISTS (
    SELECT 1 FROM map_bounds.compilation_member cm WHERE cm.compilation_id = sources.source_id
  );
