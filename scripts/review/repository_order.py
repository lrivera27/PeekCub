"""Favorites and manual positions are independent of which repositories are saved."""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import TypedDict, TypeAlias

from local_git import ReviewError


class VisibleOrder(TypedDict):
    favorites: list[str]
    order: list[str]


@dataclass(frozen=True, slots=True)
class Favorite:
    group: str
    favorite: bool


@dataclass(frozen=True, slots=True)
class Move:
    favorites: bool
    previous: tuple[str, ...]
    groups: tuple[str, ...]

    def respects_favorites(self, stars: set[str]) -> bool:
        if self.favorites:
            return stars.issuperset(self.previous)
        # A regular move may include the reserved positions of favorites.
        return all(old not in stars or old == new for old, new in zip(self.previous, self.groups))


OrderChange: TypeAlias = Favorite | Move


def _group(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value):
        raise ReviewError("Choose a repository from the list.")
    return value


def _groups(values: object) -> tuple[str, ...]:
    if not isinstance(values, list) or not values:
        raise ReviewError("Choose repositories to reorder.")
    groups = tuple(_group(value) for value in values)
    if len(set(groups)) != len(groups):
        raise ReviewError("A repository cannot appear twice.")
    return groups


def order_change(data: object) -> OrderChange:
    if not isinstance(data, dict):
        raise ReviewError("Expected a repository preference.")
    if data.keys() == {"group", "favorite"} and isinstance(data["favorite"], bool):
        return Favorite(_group(data["group"]), data["favorite"])
    if data.keys() != {"favorites", "previous", "groups"} or not isinstance(data["favorites"], bool):
        raise ReviewError("Choose a favorite or a new repository order.")

    previous = _groups(data["previous"])
    groups = _groups(data["groups"])
    if set(previous) != set(groups):
        raise ReviewError("The new order must contain the same repositories.")
    return Move(data["favorites"], previous, groups)


@dataclass(frozen=True, slots=True)
class RepositoryOrder:
    favorites: tuple[str, ...] = ()
    order: tuple[str, ...] = ()

    def visible(self, registered: set[str]) -> VisibleOrder:
        return VisibleOrder(favorites=[key for key in self.favorites if key in registered],
                            order=[key for key in self.order if key in registered])

    def without(self, removed: set[str]) -> RepositoryOrder:
        return RepositoryOrder(tuple(key for key in self.favorites if key not in removed),
                               tuple(key for key in self.order if key not in removed))

    def changed(self, change: OrderChange) -> RepositoryOrder:
        if isinstance(change, Favorite):
            return self._star(change)

        # Merge only the displayed tier. Hidden, unavailable and out-of-scope
        # projects retain their slots. Never clobber an intervening move.
        selected = set(change.previous)
        if not change.respects_favorites(set(self.favorites)):
            raise ReviewError("Favorites changed in another window. Refresh and try again.")
        current = self.favorites if change.favorites else self.order
        known = tuple(key for key in current if key in selected)
        if known == change.groups:
            return self
        if change.previous[:len(known)] != known:
            raise ReviewError("The repository order changed in another window. Refresh and try again.")
        replacements = iter(change.groups)
        updated = tuple(next(replacements) if key in selected else key for key in current)
        # Previously unranked repositories appeared alphabetically after ranked ones.
        updated += tuple(replacements)
        if change.favorites:
            return RepositoryOrder(updated, self.order)
        return RepositoryOrder(self.favorites, updated)

    def _star(self, change: Favorite) -> RepositoryOrder:
        if change.favorite == (change.group in self.favorites):
            return self
        if change.favorite:
            return RepositoryOrder((*self.favorites, change.group), self.order)
        return RepositoryOrder(tuple(key for key in self.favorites if key != change.group), self.order)
