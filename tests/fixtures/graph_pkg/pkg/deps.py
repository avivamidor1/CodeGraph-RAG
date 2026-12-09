"""Depends and Security in every form REFERENCES reads."""

from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Security
from fastapi.security import OAuth2PasswordBearer

from pkg.core import Base, Router, helper

app = FastAPI(dependencies=[Depends(helper)])
router = APIRouter()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")
service = Router()


def get_db():
    return 1


class Checker:
    def __call__(self):
        return True


checker = Checker()
CurrentDb = Annotated[int, Depends(get_db)]


def Depends_local(x):
    return x


@app.get("/a", dependencies=[Depends(get_db), Security(helper, scopes=["read"])])
def endpoint_a(
    db=Depends(get_db),
    user: Annotated[str, Depends(oauth2_scheme)] = "",
    current: CurrentDb = 0,
    base: Base = Depends(),
    other: Annotated[Base, Depends()] = None,
    secure=Security(get_db, scopes=["me", "items"]),
    fresh=Depends(get_db, use_cache=False),
    check=Depends(checker),
    inline=Depends(Checker()),
    method=Depends(service.make),
    by_keyword=Depends(dependency=get_db),
    bad=Depends(lambda: 1),
    missing=Depends(not_defined),
    plain=Depends_local(get_db),
):
    return db


@router.get("/b")
async def endpoint_b(db: CurrentDb):
    return db


app.include_router(router, dependencies=[Depends(get_db)])
probe = Depends(get_db)
