# First start of the all-in-one server

`domainsmanager-server` initializes a missing local SQLite database before it
starts the API, worker, scheduler, and notifier. This makes a new local project
usable without a separate migration command.

This bootstrap is intentionally limited to a SQLite path that does not yet
exist. Existing SQLite databases and every PostgreSQL deployment still require
the normal explicit `domainsmanager-migrate` deployment step before starting
application components.

When the API starts against an empty `app_user` table without
`DOMAINSMANAGER_BOOTSTRAP_ADMIN_USERNAME` and
`DOMAINSMANAGER_BOOTSTRAP_ADMIN_PASSWORD` configured, it automatically creates
a default `admin` user with a cryptographically random 12-character password
and logs the credentials once at `WARNING` level under `domainsmanager.bootstrap`.
Change this password after the first login.
