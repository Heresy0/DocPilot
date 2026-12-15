"""Register only the isolated SQLite workspaces shared across test modules."""

from backend.tests.support.api import workspace as workspace
from backend.tests.support.worker import contract_db as contract_db
