from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user
from app.db.session import get_db
from app.models import User
from app.schemas.api import SearchRequest, SearchResponse
from app.services.search import search

router = APIRouter(prefix="/search", tags=["search"])


@router.post("", response_model=SearchResponse,
             summary="Search processed documents (keyword filtering, semantic or hybrid)")
async def search_documents(body: SearchRequest, user: User = Depends(get_current_user),
                           db: AsyncSession = Depends(get_db)):
    return await search(db, user, body)
