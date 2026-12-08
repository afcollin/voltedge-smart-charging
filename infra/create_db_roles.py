"""Opretter en databaserolle pr. miljø og gør den til ejer af miljøets database. Kaldes af deploy.ps1.

Hvert miljø forbinder med sin egen rolle og adgangskode, og PUBLIC mister CONNECT, så staging-rollen
ikke kan forbinde til production-databasen ("aldrig del nøgler på tværs af miljøer").
Adgangskoderne kommer fra miljøvariabler, så de ikke står i proceslisten eller loggen.
"""

from __future__ import annotations

import os

import psycopg
from psycopg import sql


def main() -> None:
    host, admin, admin_password = os.environ["PGHOST"], os.environ["PGADMIN"], os.environ["PGADMINPASSWORD"]
    with psycopg.connect(
        host=host, dbname="postgres", user=admin, password=admin_password, sslmode="require", autocommit=True
    ) as conn:
        for env in ("staging", "production"):
            role, database = f"voltedge_{env}", f"voltedge_{env}"
            password = os.environ[f"{env.upper()}_DB_PASSWORD"]
            exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
            statement = "ALTER ROLE {} WITH LOGIN PASSWORD {}" if exists else "CREATE ROLE {} WITH LOGIN PASSWORD {}"
            conn.execute(sql.SQL(statement).format(sql.Identifier(role), sql.Literal(password)))
            # I Azure er administratoren ikke superuser. Medlemskab er nødvendigt for at skifte ejer.
            conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(role), sql.Identifier(admin)))
            conn.execute(
                sql.SQL("ALTER DATABASE {} OWNER TO {}").format(sql.Identifier(database), sql.Identifier(role))
            )
            conn.execute(sql.SQL("REVOKE CONNECT ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database)))
            # I Azure ejes public-skemaet i nye databaser af azure_pg_admin, ikke af databasens ejer.
            # Uden dette får appen "permission denied for schema public", når den opretter tabeller.
            with psycopg.connect(
                host=host, dbname=database, user=admin, password=admin_password, sslmode="require", autocommit=True
            ) as db:
                db.execute(sql.SQL("ALTER SCHEMA public OWNER TO {}").format(sql.Identifier(role)))
            print(f"  rollen {role} ejer databasen {database} og dens public-skema")


if __name__ == "__main__":
    main()
