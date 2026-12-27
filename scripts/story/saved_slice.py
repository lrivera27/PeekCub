from local_git import ReviewError
from stories import Saved, StoryStore


def saved_slice(store: StoryStore, item: str) -> Saved:
    row = store.get(item)
    if not row:
        raise ReviewError("Slice not found. Use a slice ID from story list.")
    return row
