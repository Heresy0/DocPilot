"""Mount the public API once. Match fixed search paths before contract IDs."""

from fastapi import APIRouter

from . import API_PREFIX, administration, amendments, analysis, contracts, reviews, tasks, versions

router = APIRouter()
router.include_router(analysis.router)
router.include_router(contracts.router)
router.include_router(versions.router)
router.include_router(reviews.router)
router.include_router(tasks.router)
router.include_router(amendments.router, prefix=API_PREFIX)
router.include_router(administration.router)
