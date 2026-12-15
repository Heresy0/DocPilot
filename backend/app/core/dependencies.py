"""FastAPI dependencies shared by all business routes."""

from typing import Annotated

from fastapi import Depends
from sqlalchemy.orm import Session

from ..db.dependencies import get_database_session
from ..security.dependencies import get_current_principal
from ..security.principal import Principal

Database = Annotated[Session, Depends(get_database_session)]
Identity = Annotated[Principal, Depends(get_current_principal)]
