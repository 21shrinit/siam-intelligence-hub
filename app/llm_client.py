"""
app/llm_client.py
=================
A single-source-of-truth wrapper around the LangChain LLM client.

WHY THIS EXISTS
---------------
Every LLM-using module (summary_generator, anomaly_explainer, nl_query,
root_cause) needs the same tiny dance:
  1. Look at config.LLM_PROVIDER ('gemini' or 'openai').
  2. Verify the matching API key is set (fail with a clear message if not).
  3. Construct a chat client with the configured model + temperature.

Putting that in one place means:
  - switching providers really IS a one-line change in config.py
  - every module fails the same way with the same message when keys are
    missing — no surprise traceback in module N+1
  - we can add caching / retry / logging here later without touching the
    feature modules

INTERVIEW NOTE
--------------
"LangChain abstracts the chat model behind a single .invoke() method.
This wrapper is the project's only direct dependency on
langchain-google-genai or langchain-openai — every feature module
imports get_chat_model() and stays provider-agnostic. If we wanted to
add Anthropic Claude tomorrow we'd add a third branch here and update
LLM_PROVIDER. Nothing else changes."
"""

from __future__ import annotations

import logging

from app import config

logger = logging.getLogger("llm_client")

# Module-level cache so we build ONE client per process. The Streamlit app
# in particular re-imports this module on every page load; without caching
# we'd re-construct the client (and re-validate the key) every time.
_chat_cached = None
_embed_cached = None


def get_chat_model():
    """
    Return a LangChain chat model wired for the configured provider.

    Returns:
        A ChatGoogleGenerativeAI or ChatOpenAI instance with .invoke()
        and .stream() methods.

    Raises:
        RuntimeError if the matching API key is missing.
    """
    global _chat_cached
    if _chat_cached is not None:
        return _chat_cached

    provider = config.LLM_PROVIDER
    if provider == "gemini":
        if not config.GOOGLE_API_KEY:
            raise RuntimeError(
                "GOOGLE_API_KEY is not set. Add it to .env\n"
                "  Get a free key from https://aistudio.google.com/app/apikey"
            )
        # Lazy import — keeps OpenAI users from paying the import cost.
        from langchain_google_genai import ChatGoogleGenerativeAI
        _chat_cached = ChatGoogleGenerativeAI(
            model=config.GEMINI_MODEL_NAME,
            google_api_key=config.GOOGLE_API_KEY,
            temperature=config.LLM_TEMPERATURE,
        )
        logger.info("Initialised Gemini chat model: %s",
                    config.GEMINI_MODEL_NAME)

    elif provider == "openai":
        if not config.OPENAI_API_KEY:
            raise RuntimeError(
                "OPENAI_API_KEY is not set. Add it to .env\n"
                "  Get a key from https://platform.openai.com/api-keys"
            )
        from langchain_openai import ChatOpenAI
        _chat_cached = ChatOpenAI(
            model=config.OPENAI_MODEL_NAME,
            api_key=config.OPENAI_API_KEY,
            temperature=config.LLM_TEMPERATURE,
        )
        logger.info("Initialised OpenAI chat model: %s", config.OPENAI_MODEL_NAME)

    else:
        raise RuntimeError(
            f"LLM_PROVIDER='{provider}' is not supported. "
            "Set LLM_PROVIDER=gemini or LLM_PROVIDER=openai in .env."
        )

    return _chat_cached


def get_embeddings():
    """
    Return a LangChain embeddings client.

    We use a LOCAL sentence-transformer rather than a cloud API. See the
    comment on EMBEDDING_MODEL_NAME in app/config.py for the rationale —
    short version: free, fast (CPU-friendly), no rate limit, fully
    offline. The model downloads automatically on first use (~90 MB).

    Returns:
        A langchain_huggingface.HuggingFaceEmbeddings instance.
    """
    global _embed_cached
    if _embed_cached is not None:
        return _embed_cached

    from langchain_huggingface import HuggingFaceEmbeddings
    _embed_cached = HuggingFaceEmbeddings(
        model_name=config.EMBEDDING_MODEL_NAME,
        # CPU is more than fast enough for 3000 docs × 384 dims. Swap to
        # 'cuda' here if a GPU is available; no other code has to change.
        model_kwargs={"device": "cpu"},
        encode_kwargs={"normalize_embeddings": True},  # cosine-ready vectors
    )
    logger.info("Initialised local embeddings model: %s",
                config.EMBEDDING_MODEL_NAME)
    return _embed_cached


#: Sentinel prefix prepended to every error fallback string returned by
#: :func:`safe_invoke`. Callers that want to distinguish "LLM hit an error"
#: from "LLM returned empty content" can check ``str.startswith(LLM_ERROR_PREFIX)``.
LLM_ERROR_PREFIX = "[LLM error:"


def safe_invoke(prompt: str, fallback: str | None = None) -> str:
    """
    Wrapper that calls .invoke() and degrades gracefully on errors.

    Args:
        prompt: full prompt text.
        fallback: string to return if the LLM call fails. If ``None``
            (default) the return value will be
            ``"[LLM error: <ExceptionClass>]"`` so callers can detect
            failure reliably via :data:`LLM_ERROR_PREFIX`.

    Returns:
        Model's response text, or `fallback` on any error.
    """
    try:
        result = get_chat_model().invoke(prompt)
        # LangChain returns an AIMessage; .content is the text.
        return getattr(result, "content", str(result))
    except Exception as exc:  # noqa: BLE001
        # Log full error for debugging but never let it bubble up — every
        # caller has its own degradation strategy and the LLM is allowed
        # to fail without taking the dashboard down.
        logger.error("LLM call failed: %s", exc)
        if fallback is not None:
            return fallback
        return f"{LLM_ERROR_PREFIX} {type(exc).__name__}]"
