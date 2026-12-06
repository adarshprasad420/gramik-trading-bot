import pytest
from sqlalchemy.orm import sessionmaker

from app.database.session import init_db, make_engine


@pytest.fixture(autouse=True)
def rules_only(monkeypatch):
    """Chat tests stay deterministic. The Streamlit app still uses a key when one is set."""
    monkeypatch.setattr("app.intelligence.reader.LLM_API_KEY", "")


@pytest.fixture
def session():
    engine = make_engine("sqlite:///:memory:")
    init_db(engine, seed=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    db = factory()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()
