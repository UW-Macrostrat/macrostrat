var async = require("async"),
  _ = require("underscore"),
  credentials = require("./credentials"),
  csv = require("csv-express"),
  api = require("./api"),
  validator = require("validator"),
  dbgeo = require("dbgeo"),
  topojson = require("topojson");
const named = require("yesql").pg;
const { Client, Pool } = require("pg");

import defs from "./defs";

enum APICapability {
  COMPOSITE_PROJECTS = "composite-projects",
  MAP_REFS = "map-refs",
  COLUMN_REF_TYPES = "column-ref-types",
}

(function () {
  var larkin: any = {};

  // Store a global mapping of connection pools, so we don't overload PG with connections
  const connectionPoolStore: { [key: string]: typeof Pool } = {};

  larkin.trace = function (...args: any[]) {
    if (credentials.debug === false) {
      return;
    }
    console.log(...args);
  };

  larkin.queryPgAsync = function (
    db: string,
    sql: string,
    params: any = {},
  ): Promise<any> {
    return new Promise((resolve, reject) => {
      larkin.queryPg(db, sql, params, (err: any, result: any) => {
        if (err) {
          reject(err);
        } else {
          resolve(result);
        }
      });
    });
  };

  //added new method to query from Maria data in the new PG database after migration
  larkin.queryPg = function (db, sql, params, callback) {
    //add console.logs for debug mode in the future
    const nameMapping = credentials.postgresDatabases ?? {};
    const dbName = nameMapping[db] ?? db;

    // In recent versions of node, we have to ensure that we don't reject unauthorized SSL connections.
    // We could eventually make sure we carry a valid SSL certificate, but this is easier for now.
    let sslConfig: any = {
      rejectUnauthorized: false,
    };

    let connectionDetails = {};
    const postgresCfg = credentials.pg;

    const inURLMode = postgresCfg.macrostratDatabaseURL != null;
    if (inURLMode) {
      let connectionString = postgresCfg.macrostratDatabaseURL;
      if (dbName == "elevation") {
        connectionString = postgresCfg.elevationDatabaseURL;
      }
      if (dbName == "alice") {
        connectionString = postgresCfg.aliceDatabaseURL;
      }
      if (dbName == "rockd") {
        connectionString = postgresCfg.rockdDatabaseURL;
      }
      if (dbName == "whos_on_first") {
        connectionString = postgresCfg.whosOnFirstDatabaseURL;
      }

      if (
        connectionString.includes("localhost") ||
        connectionString.includes("sslmode=disable")
      ) {
        sslConfig = false;
      }

      connectionDetails = { connectionString, ssl: sslConfig };
    } else {
      if (connectionDetails.host == "localhost") {
        sslConfig = false;
      }
      connectionDetails = { ssl: sslConfig, ...credentials.pg };
      // Attempt to infer the database name from the connection string
      for (const dbname in ["elevation", "alice", "whos_on_first", "rockd"]) {
        if (dbName == dbname) {
          connectionDetails.database = dbname;
        }
      }
    }

    //logs any pool connection problems so pod network issues can be identified
    if (!connectionPoolStore[dbName]) {
      const pool = new Pool({
        ...connectionDetails,
        connectionTimeoutMillis: 10000,
      });
      const timestamp = new Date()
        .toISOString()
        .split("T")[1]
        .replace(/\.\d+Z$/, " UTC");
      pool.on("error", (err) => {
        larkin.log(
          "error",
          `${timestamp} Unexpected error on idle pool client: ${err.message}`,
        );
      });
      connectionPoolStore[dbName] = pool;
    }

    const pool = connectionPoolStore[dbName];
    const errorMessage = "invalid input value for enum";

    pool.connect(function (err, client, done) {
      if (err) {
        larkin.log("error", "error connecting - " + err);
        callback(err);
      } else if (Array.isArray(params)) {
        larkin.trace("Params is array: \n", sql);
        larkin.trace(params);
        client.query(sql, params, function (err, result) {
          done();
          if (err) {
            larkin.log("error", err);
            callback(err);
          } else {
            callback(null, result);
          }
        });
      } else if (typeof params === "object") {
        //named uses yesql to modify the params dict and sql named parameters into an array before querying PG.
        //client.query can only accept numerical indices in sql syntax and an array for parameter values.
        const preparedQuery = named(sql)(params);
        larkin.trace(
          "Params is object, Yesql parsed query: ",
          preparedQuery.text,
        );
        larkin.trace("Yesql parsed parameters: ", preparedQuery.values);
        client.query(
          preparedQuery.text,
          preparedQuery.values,
          function (err, result) {
            done();
            if (err) {
              larkin.log("error", err);
              callback(err);
            } else {
              callback(null, result);
            }
          },
        );
      }
    });
  };

  larkin.capabilities = new Set<APICapability>([]);

  larkin.hasCapability = function (capability: APICapability) {
    /** Check to see if the API framework/database supports a given capability.
     * This is not exposed to clients and is used for eventual consistency. */
    return larkin.capabilities.has(capability);
  };

  larkin.toUnnamed = function (sql, params) {
    var placeholders = sql.match(
        /(?:\?)|(?::(\d+|(?::?[a-zA-Z][a-zA-Z0-9_]*)))/g,
      ),
      newParams = [];

    for (var i = 0; i < placeholders.length; i++) {
      var flag = placeholders[i].substr(0, 2) === "::" ? "::" : ":",
        sub = flag === "::" ? "??" : "?";

      sql = sql.replace(placeholders[i], sub);
      newParams.push(params[placeholders[i].replace(flag, "")]);
    }

    return [sql, newParams];
  };

  larkin.sendImage = function (req, res, next, data, isCached) {
    //  console.log(data)
    res.set("Content-Type", "image/jpeg");
    res.set("Content-Length", Buffer.byteLength(data, "utf8"));
    res.set("Redis-cache-hit", isCached);
    res.set("Accept-Ranges", "bytes");
    res.end(data);
  };

  /** Warnings for query parameters the route's definition does not list, and
   * that it therefore ignores. Not an error, so as not to break clients that
   * send extra parameters. */
  larkin.unknownParameterWarnings = function (
    req,
    routePath: string,
  ): string[] {
    const known = defs[routePath]?.options?.parameters;
    if (known == null) return [];
    const unknown = Object.keys(req.query).filter((d) => !(d in known));
    if (unknown.length === 0) return [];
    return [
      `Unknown parameter${unknown.length > 1 ? "s" : ""} ignored: ${unknown.join(", ")}. ` +
        `See /api/v${api.version}${routePath} for the parameters this route accepts.`,
    ];
  };

  larkin.sendData = function (req, res, next, options, outgoing) {
    if (options.warnings?.length) {
      // Also as a header, for the bare and CSV formats, which have no envelope
      res.set(
        "X-Macrostrat-Warning",
        // A header value must be printable ASCII; parameter names are not
        options.warnings.join(" ").replace(/[^\x20-\x7e]/g, "?"),
      );
    }
    if (!options.format) {
      options.format = api.acceptedFormats.standard[req.query.format]
        ? req.query.format
        : "json";
    }
    if (!options.bare) {
      options.bare = api.acceptedFormats.bare[req.query.format] ? true : false;
    }

    if (options && options.format === "csv") {
      return res.csv(outgoing.data, true);
    }

    if (options && options.bare) {
      return res
        .set("Content-type", "application/json; charset=utf-8")
        .send(JSON.stringify(outgoing.data, null, 0));
    }

    //added error handling if refs query returns an error
    if (options.refs) {
      larkin.getRefs(options.refs, outgoing.data, function (error, refs) {
        if (error) {
          larkin.log("error", error);
          return larkin.error(req, res, next, error.message, 500);
        }

        outgoing.refs = refs;
        return larkin.finishSend(req, res, next, options, outgoing);
      });
    } else {
      return larkin.finishSend(req, res, next, options, outgoing);
    }
  };

  larkin.finishSend = function (req, res, next, options, outgoing) {
    var responseObject = {
      success: {
        v: api.version,
        license: api.license,
        data: outgoing.data,
      },
    };

    if (outgoing.refs) {
      responseObject.success["refs"] = outgoing.refs;
    }

    if (options?.warnings?.length) {
      responseObject.success["warnings"] = options.warnings;
    }

    if ((options && options.compact) || outgoing.data.length <= 5) {
      return res
        .set("Content-type", "application/json; charset=utf-8")
        .send(JSON.stringify(responseObject, null, 0));
    }

    return res.json(responseObject);
  };

  larkin.info = function (req, res, next) {
    var formatted = (req.baseUrl + req.route.path)
      .replace("/api/v" + api.version, "")
      .replace("/api", "")
      .replace(/\/$/, "")
      .replace("/v" + api.version, "");
    this.defineRoute(formatted, function (definition) {
      res.json({
        success: definition,
      });
    });
  };

  larkin.defineCategory = function (category, callback) {
    var available = {};
    for (var key in defs) {
      if (
        defs[key].parent &&
        defs[key].parent === category &&
        defs[key].visible
      ) {
        available[key] = defs[key].description;
      }
    }

    callback(null, {
      v: api.version,
      description: defs["/defs"].description,
      routes: available,
    });
  };

  /** SQLSTATE class 22 (data exception) means the request supplied a value the
   * database could not accept, such as a non-integer ID: a client error. */
  larkin.isInvalidInputError = function (err: any): boolean {
    return typeof err?.code === "string" && err.code.startsWith("22");
  };

  larkin.error = function (req, res, next, message, code) {
    const timestamp = new Date()
      .toISOString()
      .split("T")[1]
      .replace(/\.\d+Z$/, " UTC");
    larkin.log(
      "error",
      `${timestamp} - ${req.originalUrl ?? req.url} - ${message?.message ?? message}`,
    );

    const statusCode =
      code ||
      message?.status ||
      (larkin.isInvalidInputError(message) ? 400 : 500);
    // Report an error object by its message, not its serialized fields
    if (message instanceof Error) {
      message = message.message;
    }
    var responseMessage = message
      ? message
      : "Something went wrong. Please contact the Macrostrat team.";
    if (statusCode === 500 || statusCode === 404) {
      return res.status(statusCode).json({
        error: {
          message: responseMessage,
        },
      });
    } else {
      var formatted = (req.baseUrl + (req.route?.path ?? ""))
        .replace("/api/v" + api.version, "")
        .replace("/api", "")
        .replace(/\/$/, "")
        .replace("/v" + api.version, "");
      if (!defs[formatted]?.options) {
        return res.status(statusCode).json({
          error: {
            v: api.version,
            license: api.license,
            message: responseMessage,
          },
        });
      }
      this.defineRoute(formatted, function (definition) {
        res.status(statusCode).json({
          error: {
            v: api.version,
            license: api.license,
            message: responseMessage,
            about: definition,
          },
        });
      });
    }
  };

  larkin.log = function (type, obj) {
    let message = obj;
    if (typeof obj === "object" && "message" in obj) {
      message = obj.message;
    }
    if (type === "error") {
      console.error("ERROR:", message);
    } else if (type === "warning") {
      console.warn("WARNING:", message);
    } else if (type === "info") {
      console.info("INFO", message);
    }
    larkin.trace(obj);
  };

  // Will return all field definitions
  larkin.defineFields = function (route, callback) {
    var routeDefs = {};
    async.each(
      defs[route]?.options?.fields,
      function (field, callback) {
        if (defs.define.hasOwnProperty(field)) {
          routeDefs[field] = defs.define[field];
        } else {
          routeDefs[field] = "";
        }
        callback();
      },
      function (error, result) {
        callback(routeDefs);
      },
    );
  };

  // Get the metadata for a given route
  larkin.defineRoute = function (route, callback) {
    this.defineFields(route, function (fields) {
      var routeDefinition = {
        v: api.version,
        license: api.license,
        description: defs[route].description,
        options: {
          parameters: defs[route].options.parameters,
          output_formats: defs[route].options.output_formats,
          examples: defs[route].options.examples,
        },
      };
      if (defs[route].options.response_types) {
        routeDefinition.options.response_types =
          defs[route].options.response_types;
      }
      routeDefinition.options.fields = fields;
      callback(routeDefinition);
    });
  };

  /** New: check for invalid parameters based on the route definition */
  larkin.checkParameterValidity = function (
    req,
    routePath,
  ): {
    validParams: string[];
    invalidParams: string[];
  } {
    const routeDef = defs[routePath];
    const validParams = Object.keys(routeDef.options.parameters);
    const invalidParams = Object.keys(req.query).filter(
      (d) => !validParams.includes(d),
    );
    if (invalidParams.length > 0) {
      throw new Error("Invalid parameters: " + invalidParams.join(", "));
    }
    return;
  };

  /** Decimal places kept in the coordinates of every geographic response:
   * about 1 m at the equator, finer than the data the API serves. */
  larkin.COORDINATE_PRECISION = 5;

  function roundPositions(coords: any[], precision: number): any[] {
    return coords.map((c) =>
      Array.isArray(c)
        ? roundPositions(c, precision)
        : Number.isFinite(c)
          ? Number(c.toFixed(precision))
          : c,
    );
  }

  /** A GeoJSON geometry with its coordinates rounded. A point without a
   * location, such as a row with a null lat/lng, becomes a null geometry. */
  larkin.roundGeometry = function (
    geom: any,
    precision: number = larkin.COORDINATE_PRECISION,
  ) {
    if (geom == null) return null;
    if (geom.type === "GeometryCollection") {
      return {
        ...geom,
        geometries: geom.geometries.map((g) =>
          larkin.roundGeometry(g, precision),
        ),
      };
    }
    if (
      geom.type === "Point" &&
      !(
        geom.coordinates?.length >= 2 && geom.coordinates.every(Number.isFinite)
      )
    ) {
      return null;
    }
    return {
      ...geom,
      coordinates: roundPositions(geom.coordinates, precision),
    };
  };

  /** `dbgeo.parse` for every geographic response: builds GeoJSON from query
   * rows, rounds coordinates to COORDINATE_PRECISION, and converts to TopoJSON
   * if asked, so that both formats carry the same coordinates. dbgeo's own
   * `precision` option would turn a missing geometry into `{}`, and throw on a
   * point with a null coordinate. */
  larkin.geoParse = function (data, params, callback) {
    const { outputFormat = "geojson", precision, ...rest } = params ?? {};
    try {
      dbgeo.parse(
        data,
        { ...rest, outputFormat: "geojson" },
        (error, geojson) => {
          if (error) return callback(error);
          for (const feature of geojson.features) {
            feature.geometry = larkin.roundGeometry(feature.geometry);
          }
          if (outputFormat !== "topojson") return callback(null, geojson);
          callback(
            null,
            topojson.topology(
              { output: geojson },
              {
                "property-transform": (feature) => feature.properties,
                quantization: null,
              },
            ),
          );
        },
      );
    } catch (error) {
      // dbgeo throws, rather than calling back, on a geometry it cannot parse
      callback(error);
    }
  };

  larkin.geoParseAsync = function (data, params): Promise<any> {
    return new Promise((resolve, reject) => {
      larkin.geoParse(data, params, (error, result) =>
        error ? reject(error) : resolve(result),
      );
    });
  };

  larkin.getOutputFormat = function (requestedFormat) {
    switch (requestedFormat) {
      case "geojson_bare":
        return "geojson";
      case "topojson_bare":
        return "topojson";
      default:
        return requestedFormat === "geojson" || requestedFormat === "topojson"
          ? requestedFormat
          : "geojson";
    }
  };

  larkin.jsonifyPipes = function (data, type) {
    if (data) {
      data = data.split("|").filter(function (d) {
        if (d) {
          return d;
        }
      });
      if (type === "integers") {
        return data.map(function (d) {
          return parseInt(d);
        });
      } else if (type === "floats") {
        return data.map(function (d) {
          return parseFloat(d);
        });
      } else if (type === "strings") {
        return data;
      } else {
        return data;
      }
    } else {
      return [];
    }
  };

  larkin.verifyKey = function (key, callback) {
    if (!validator.isUUID(key)) {
      callback("Invalid key", null);
    } else {
      this.queryPg(
        "geomacro",
        "SELECT key, admin FROM apikeys WHERE key = $1",
        [key],
        function (error, data) {
          if (error) {
            callback("Internal issue", null);
          } else if (data.rows && data.rows.length === 1) {
            callback(null, { valid: true, info: data.rows[0] });
          } else {
            callback(null, { valid: false });
          }
        },
      );
    }
  };

  larkin.parseMultipleIds = function (requested_ids) {
    try {
      // Pass a value that is not a number through unchanged, so the database
      // rejects it by the value that was sent rather than as "NaN"
      return requested_ids.split(",").map(function (d) {
        const id = parseInt(d);
        return Number.isNaN(id) ? d : id;
      });
    } catch (e) {
      return requested_ids;
    }
  };

  larkin.parseMultipleStrings = function (text) {
    return text.split(",").map(function (d) {
      return d;
    });
  };

  larkin.findNumberInString = function (obj) {
    var matches = obj.replace(/,/g, "").match(/(\+|-)?((\d+(\.\d+)?)|(\.\d+))/);
    return (matches && matches[0]) || null;
  };

  larkin.fixLiths = function (obj) {
    return obj.split("|").map(
      function (d) {
        var prop = parseFloat(this.findNumberInString(d)),
          type = d
            .replace(prop, "")
            .replace(/\.\d+/, "")
            .replace("0", "")
            .replace("00", "")
            .trim();

        // WTF? No idea why this is necessary...
        type = type.replace("0", "");
        type = type.trim();

        return { type: type, prop: prop };
      }.bind(this),
    );
  };

  larkin.pipifyLiths = function (data) {
    return data
      .map(function (d) {
        return d.type + " ~ " + d.prop;
      })
      .join("|");
  };

  // Handle lith_atts
  larkin.pipifyAttrs = function (data) {
    if (!data || !data.length) return "";
    return data
      .map(function (attr) {
        return (
          (attr.atts ? attr.atts.join(" ") + " " : "") +
          attr.name +
          " " +
          attr.type +
          " " +
          attr.class +
          " " +
          (attr.prop ? " ~ " + attr.prop : "")
        );
      })
      .join("|");
  };

  larkin.summarizeAttribute = function (data, type) {
    var mommaCat = _.flatten(
      data.map(function (d) {
        return d[type];
      }),
    ).filter(function (d) {
      if (d) {
        return d;
      }
    });

    if (mommaCat.length < 1) {
      return [];
    }

    var cats = _.groupBy(mommaCat, function (d) {
        return d[type + "_id"];
      }),
      total_cats = Object.keys(cats)
        .map(function (cat) {
          return cats[cat].length;
        })
        .reduce(function (a, b) {
          return a + b;
        }, 0),
      parsedCats = [];

    Object.keys(cats).forEach(function (d) {
      if (type === "lith") {
        var prop = parseFloat(
          (
            cats[d]
              .map(function (j) {
                return j.prop;
              })
              .reduce(function (a, b) {
                return a + b;
              }, 0) / data.length
          ).toFixed(4),
        );
      } else {
        var prop = parseFloat((cats[d].length / total_cats).toFixed(4));
      }

      var kitten = {
        name: cats[d][0].name,
        type: cats[d][0].type,
        class: cats[d][0].class,
        prop: prop,
      };

      kitten[type + "_id"] = parseInt(d);
      parsedCats.push(kitten);
    });

    return parsedCats;
  };

  larkin.normalizeLng = function (lng) {
    // via https://github.com/Leaflet/Leaflet/blob/32c9156cb1d1c9bd53130639ec4d8575fbeef5a6/src/core/Util.js#L87
    return ((((lng - 180) % 360) + 360) % 360) - 180;
  };

  larkin.normalizeRefField = function (content) {
    if (content) {
      content = content.toString();
      return content.substr(content.length - 1) === "."
        ? content + " "
        : content + ". ";
    }

    return "";
  };

  larkin.getRefs = function (key, data, callback) {
    // Remap if the data is topojson
    if (data.type && data.type === "Topology") {
      data = data.objects.output.geometries.map(function (d) {
        return d.properties;
      });

      // Remap if the data is geojson
    } else if (data.type && data.type === "FeatureCollection") {
      data = data.features.map(function (d) {
        return d.properties;
      });
    }

    var ref_ids = _.uniq(
      _.flatten(
        data.map(function (d) {
          return d[key];
        }),
      ),
    );

    // Macrostrat refs
    if (key === "refs" || key === "ref_id") {
      larkin.queryPg(
        "burwell",
        `SELECT id AS ref_id, pub_year, author, ref, doi, url
         FROM macrostrat.refs
         WHERE id = ANY (:ref_id)`,
        { ref_id: ref_ids },
        function (error, data) {
          var refs = {};
          if (error) {
            larkin.log("error", error);
            return callback(error);
          }
          if (!data || !data.rows) {
            return callback(null, null);
          }
          for (var i = 0; i < data.rows.length; i++) {
            refs[data.rows[i]["ref_id"]] =
              larkin.normalizeRefField(data.rows[i].author) +
              larkin.normalizeRefField(data.rows[i].ref) +
              larkin.normalizeRefField(data.rows[i].pub_year) +
              larkin.normalizeRefField(data.rows[i].doi) +
              larkin.normalizeRefField(data.rows[i].url);
          }
          callback(null, refs);
        },
      );

      // Else burwell sources
    } else {
      larkin.queryPg(
        "burwell",
        `SELECT source_id,
                name,
                COALESCE(url, '') url,
                COALESCE(ref_title, '') ref_title,
                COALESCE(authors, '') authors,
                COALESCE(ref_year, '') ref_year,
                COALESCE(ref_source, '') ref_source,
                COALESCE(isbn_doi, '') isbn_doi
         FROM maps.sources
         WHERE source_id = ANY ($1)`,
        [ref_ids],
        function (error, result) {
          var refs = {};

          for (var i = 0; i < result.rows.length; i++) {
            refs[result.rows[i]["source_id"]] =
              larkin.normalizeRefField(result.rows[i].authors) +
              larkin.normalizeRefField(result.rows[i].ref_title) +
              larkin.normalizeRefField(result.rows[i].isbn_doi) +
              larkin.normalizeRefField(result.rows[i].ref_source);
          }

          callback(null, refs);
        },
      );
    }
  };

  /**
  portscanner.checkPortStatus(6379, "127.0.0.1", function (error, status) {
    if (status === "open") {
      larkin.log("Using Redis cache for columns");
      var redis = require("redis");
      larkin.cache = redis.createClient(6379, "127.0.0.1");
      larkin.cache.fetch = function (key, callback) {
        larkin.cache.get(key, function (error, data) {
          callback(JSON.parse(data));
        });
      };
    } else {
      larkin.log("Using memory cache for columns");
      larkin.cache = require("memory-cache");
      larkin.cache.fetch = function (key, callback) {
        callback(larkin.cache.get(key));
      };
    }
    console.log("Initialized cache");
  });

    On API startup cache the following:
      + All columns (with geometries)
      + All columns (without geometries)

    To refresh these caches without restarting the API an HTTP request can be
    made to /columns/refresh-cache?cacheRefreshKey= with the value of
    exports.cacheRefreshKey found in ./credentials.js
  */

  const PROBE_ATTEMPTS = 5;
  const PROBE_RETRY_DELAY_MS = 2000;

  /** Only a missing table, column, function or schema means the database lacks
   * a capability. SQLSTATE class 42 covers the first three, 3F000 the last. */
  function isMissingSchema(err: any): boolean {
    const code = err?.code;
    if (typeof code !== "string") return false;
    return code.startsWith("42") || code === "3F000";
  }

  // A refused connection arrives as an AggregateError with an empty message
  function describeError(err: any): string {
    return err?.message || err?.code || String(err);
  }

  /** Enable a capability if its probe succeeds. A replica that silently drops
   * one after a transient failure serves different data from its siblings. */
  async function probeCapability(
    capability: APICapability,
    probe: () => Promise<any>,
  ) {
    for (let attempt = 1; ; attempt++) {
      try {
        await probe();
        larkin.capabilities.add(capability);
        return;
      } catch (err) {
        if (isMissingSchema(err)) {
          console.log(
            `Capability ${capability} not supported: ${describeError(err)}`,
          );
          return;
        }
        if (attempt >= PROBE_ATTEMPTS) {
          throw new Error(
            `Could not check capability ${capability}: ${describeError(err)}`,
          );
        }
        larkin.log(
          "warning",
          `Checking capability ${capability} failed (attempt ${attempt}), retrying: ${describeError(err)}`,
        );
        await new Promise((r) => setTimeout(r, PROBE_RETRY_DELAY_MS * attempt));
      }
    }
  }

  larkin.checkCapabilities = async function (): Promise<Set<APICapability>> {
    console.log("Checking API capabilities...");

    await probeCapability(APICapability.COMPOSITE_PROJECTS, () =>
      Promise.all([
        larkin.queryPgAsync(
          "macrostrat",
          `SELECT COUNT(*)::integer FROM macrostrat.projects_tree`,
        ),
        larkin.queryPgAsync(
          "macrostrat",
          `SELECT slug FROM macrostrat.projects WHERE is_composite = true LIMIT 1`,
        ),
        larkin.queryPgAsync(
          "macrostrat",
          `SELECT macrostrat.core_project_ids()`,
        ),
      ]),
    );

    // `refs` on map polygons, combined across levels by the database
    await probeCapability(APICapability.MAP_REFS, () =>
      larkin.queryPgAsync(
        "burwell",
        `SELECT * FROM map_bounds.polygon_refs_for(0)`,
      ),
    );

    // Verbs and locators on `col_refs`, for `refs_expanded` on columns
    await probeCapability(APICapability.COLUMN_REF_TYPES, () =>
      larkin.queryPgAsync(
        "burwell",
        `SELECT cr.locator, cr.locator_url, t.label
         FROM macrostrat.col_refs cr
         JOIN macrostrat.ref_type t ON t.id = cr.ref_type
         LIMIT 0`,
      ),
    );

    if (larkin.capabilities.size > 0) {
      let msg = "Progressive enhancements enabled:\n";
      larkin.capabilities.forEach((cap) => {
        msg += `- ${cap}\n`;
      });
      larkin.log("info", msg);
    } else {
      larkin.log("info", "No enhancements available.");
    }

    return larkin.capabilities;
  };

  module.exports = larkin;
})();
