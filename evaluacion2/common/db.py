import os

import psycopg
from psycopg.rows import dict_row


def connect(dbname: str, user: str, password: str):
    return psycopg.connect(
        host=os.environ["DB_HOST"],
        port=5432,
        dbname=dbname,
        user=user,
        password=password,
        row_factory=dict_row,
        connect_timeout=5,
    )
