from pydantic import BaseModel


class Document(BaseModel):
    celex_id: str
    text: str
    labels: list[str]  # EUROVOC level_1 concept IDs (broad domains)
    labels_l2: list[str] = []  # level_2 (microthesauri)
    labels_l3: list[str] = []  # level_3 (specific concepts)
    # Act metadata from EUR-Lex; MultiEURLEX rows carry none of it.
    title: str = ""
    date: str | None = None  # ISO date of the act
    in_force: bool | None = None


class Chunk(BaseModel):
    text: str
    celex_id: str
    labels: list[str]  # EUROVOC level_1 concept IDs (broad domains)
    labels_l2: list[str] = []  # level_2 (microthesauri)
    labels_l3: list[str] = []  # level_3 (specific concepts)
    chunk_index: int = 0
    title: str = ""
    date: str | None = None
    in_force: bool | None = None


__all__ = ["Document", "Chunk"]
