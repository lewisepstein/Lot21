from sqlalchemy import Column, DateTime, Integer, Numeric, String, func

from models.base import Base


class GeminiBalance(Base):
    """Balance read from Google AI Studio and entered by an admin; the latest row counts."""
    __tablename__ = "gemini_balance"

    id = Column(Integer, primary_key=True, autoincrement=True)
    balance_usd = Column(Numeric(12, 2), nullable=False)
    set_by = Column(String(255), nullable=True)
    set_on = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class GeminiUsage(Base):
    """One Gemini call made by Lottie, with its estimated cost."""
    __tablename__ = "gemini_usage"

    id = Column(Integer, primary_key=True, autoincrement=True)
    created_on = Column(DateTime(timezone=True), server_default=func.now(), nullable=False, index=True)
    model = Column(String(100), nullable=False)
    prompt_tokens = Column(Integer, nullable=False, default=0)
    cached_tokens = Column(Integer, nullable=False, default=0)
    output_tokens = Column(Integer, nullable=False, default=0)
    image_tokens = Column(Integer, nullable=False, default=0)
    images = Column(Integer, nullable=False, default=0)
    cost_usd = Column(Numeric(12, 6), nullable=False)
    # Which Lottie feature made the call, and the start of the user's request
    feature = Column(String(60), nullable=True)
    prompt = Column(String(200), nullable=True)
    # Input tokens the call would have used without Lottie's cost optimisations
    # (NULL = same as prompt_tokens; 0 for a cache fee, which would not exist)
    baseline_prompt_tokens = Column(Integer, nullable=True)
