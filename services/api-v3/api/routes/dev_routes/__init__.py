"""
The data models used across the convert endpoints. The FieldSite interchange
models come from the digitalcrust.interchange-schemas package, shared with other
tools; the request bodies of these endpoints are defined here.
"""

from typing import Optional

from digitalcrust.interchange_schemas import (
    BeddingFacing,
    FieldSite,
    Location,
    Observation,
    Photo,
    PlanarOrientation,
)
from pydantic import BaseModel

__all__ = [
    "BeddingFacing",
    "FieldSite",
    "Location",
    "Observation",
    "Photo",
    "PlanarOrientation",
    "ImageSyncRequest",
    "ResyncPhotosRequest",
    "SyncCheckinsRequest",
]


class ImageSyncRequest(BaseModel):
    """
    The request body for the image sync endpoint.
    The caller provides the checkin to sync, both tokens for authentication,
    and StraboSpot spot ID to link the image to.
    """

    checkin_id: int
    strabo_token: str
    rockd_token: str
    spot_id: Optional[int] = None


class ResyncPhotosRequest(BaseModel):
    """
    The request body for resyncing a checkin's photos that failed to reach
    StraboSpot. Only the listed photos are uploaded; with none listed, every
    photo of the checkin is. The spot itself is not touched.
    """

    checkin_id: int
    strabo_token: str
    rockd_token: str
    photo_ids: Optional[list[int]] = None


class SyncCheckinsRequest(BaseModel):
    """
    The request body for the bulk checkin sync endpoint.
    The caller provides a list of Rockd checkins to send to StraboSpot,
    along with both tokens and the StraboSpot dataset to post the spots into.
    """

    checkins: list[dict]
    strabo_token: str
    dataset_id: int
    rockd_token: str
