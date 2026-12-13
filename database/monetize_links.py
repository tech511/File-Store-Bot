"""database/monetize_links.py - the monetize_links page (clone owner's database).

Every shortener link is saved together with the REAL link it unlocks, so the
bot never has to guess which one belongs to which.

  _id        random id used in the shareable link  t.me/<bot>?start=mon_<id>
  code       code of the real link in link_info
  real_url   the real link  (t.me/<bot>?start=<code>)
  short_url  the ads link made by the shortener website
  created_at date and time it was made
"""
import secrets
from datetime import datetime, timezone

import config


def _col(clone):
    return clone.db.db[config.MONETIZE_LINKS_COLLECTION]


def new_id() -> str:
    return secrets.token_urlsafe(8)


async def create(clone, mon_id: str, code: str, real_url: str, short_url: str, created_by: int) -> str:
    try:  # fast lookup of "does this real link already have a shortener link?"
        await _col(clone).create_index("code")
    except Exception:
        pass  # only a speed-up
    await _col(clone).insert_one(
        {
            "_id": mon_id,
            "code": code,
            "real_url": real_url,
            "short_url": short_url,
            "created_by": created_by,
            "created_at": datetime.now(timezone.utc),
        }
    )
    return mon_id


async def get(clone, mon_id: str):
    return await _col(clone).find_one({"_id": mon_id})


async def find_by_code(clone, code: str):
    return await _col(clone).find_one({"code": code})


async def delete_by_code(clone, code: str) -> int:
    """Called when the real link is deleted, so no dead shortener link stays behind."""
    return (await _col(clone).delete_many({"code": code})).deleted_count


async def retarget(clone, old_code: str, new_code: str, real_url: str) -> int:
    """The real link got a custom name: shortener links must open the new one."""
    res = await _col(clone).update_many({"code": old_code}, {"$set": {"code": new_code, "real_url": real_url}})
    return res.modified_count


async def delete_except(clone, keep_codes: list) -> int:
    """Used by "delete all": removes every shortener link except the ones of kept links."""
    return (await _col(clone).delete_many({"code": {"$nin": keep_codes}})).deleted_count


async def delete_all(clone) -> int:
    return (await _col(clone).delete_many({})).deleted_count


async def count(clone) -> int:
    return await _col(clone).count_documents({})


async def list_page(clone, page: int, per_page: int) -> list:
    """Newest first."""
    cursor = _col(clone).find({}).sort("created_at", -1).skip(page * per_page).limit(per_page)
    return await cursor.to_list(length=per_page)
