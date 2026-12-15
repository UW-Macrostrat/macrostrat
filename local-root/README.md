# Macrostrat local installation

This is the root for running Macrostrat locally.

## Installation

- Install Docker and the Macrostrat command-line application
- Create a basic configuration file

## Create a basic configuration file

_More information coming soon_

### Set the password for the database superuser

This is a chicken-and-egg problem currently

```sh
macrostrat db psql -c "ALTER USER macrostrat_admin WITH PASSWORD '<info>';"
```

### Create the database

An empty database can be built from the schema in this repository:

```sh
macrostrat schema provision
```

The connecting user must be a superuser named `macrostrat-admin`:
`schema/core/0000-roles.sql` grants roles to that name and `0000-globals.sql`
creates extensions. On a database outside the cluster, the run exits 0 and
reports some changes it could not apply. These are expected:

- roles the cluster operator creates (`macrostrat-reader`, `rockd-reader`,
  `xdd-writer`, `logs-writer`, `postgres`);
- the foreign server `elevation` and its table `public.srtm1`;
- `audit.enable(...)` and the `temp` schema.

The tables are empty. The reference tables the map pipeline reads (intervals,
lithologies, strat names) can be filled from the public API's `defs`
endpoints.

Alternatively, load a database dump:

```sh
macrostrat db restore <dump-file>
```
