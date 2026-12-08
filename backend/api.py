"""
FastAPI Backend for AI Contract Risk Analyzer.

This module provides a RESTful API wrapper around the retrieval pipeline's
analyze_contract() function, enabling web-based contract risk analysis.
"""

import logging
import os
import sys
import tempfile
from datetime import datetime, timezone
from typing import List, Dict, Any, Optional, Tuple

# Bootstrap imports: Ensure the backend directory is in the Python path
backend_dir = os.path.dirname(os.path.abspath(__file__))
if backend_dir not in sys.path:
    sys.path.insert(0, backend_dir)

from fastapi import FastAPI, File, Form, UploadFile, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from chat_orchestrator import answer_contract_question, build_summary
from chat_session_store import (
    add_message,
    cleanup_expired_sessions,
    create_session,
    delete_session,
    get_messages,
    get_session,
    init_db,
    is_db_ready,
    list_sessions,
    touch_session,
)
from retrieval_pipeline import analyze_contract, analyze_contract_text
from retrieval_pipeline.agreement_profiles import (
    get_agreement_type_user_type_map,
    validate_agreement_selection,
)
from retrieval_pipeline.pdf_extractor import validate_pdf
from retrieval_pipeline.config import (
    CHAT_MAX_QUESTION_CHARS,
    CHAT_SESSION_TTL_SEC,
    DEFAULT_CONTEXT_AGREEMENT_TYPE,
    DEFAULT_CONTEXT_USER_TYPE,
    setup_logging,
)
from retrieval_pipeline.llm_reasoner import get_model_service_status, summarize_contract_analysis

# Configure logging
setup_logging()
logger = logging.getLogger(__name__)
init_db()

# Initialize FastAPI app
app = FastAPI(
    title="AI Contract Risk Analyzer API",
    description="Analyze contract PDFs for risky clauses using AI-powered similarity search",
    version="1.0.0"
)

# Configure CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"] if os.getenv("ALLOW_ALL_ORIGINS", "true").lower() in ["1", "true", "yes"] else ["http://localhost:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# Response models
class SimilarClause(BaseModel):
    """A similar clause retrieved from the Pinecone knowledge base."""
    text: str
    score: float
    severity: str
    clause_type: str
    match_id: Optional[str] = None
    rule_id: Optional[str] = None
    rule_name: Optional[str] = None


class ClauseResult(BaseModel):
    """Individual clause risk analysis result."""
    clause: str
    risk_level: str
    explanation: str
    similar_clauses: List[SimilarClause] = []


class AnalysisResponse(BaseModel):
    """Complete contract analysis response."""
    results: List[ClauseResult]
    session_id: Optional[str] = None
    agreement_type: Optional[str] = None
    user_type: Optional[str] = None


class SummaryResponse(BaseModel):
    """Contract summary response."""
    summary: str


class HealthResponse(BaseModel):
    """Service health response including model-server status."""
    status: str
    api: str
    model_server: str
    chatbot_db: str
    model_server_url: str
    llm_provider: Optional[str] = None
    llm_model: Optional[str] = None
    timestamp: str


class AgreementOption(BaseModel):
    """Allowed agreement type and associated user types."""
    agreement_type: str
    user_types: List[str]


class AgreementOptionsResponse(BaseModel):
    """Agreement metadata used by frontend form selectors."""
    options: List[AgreementOption]


class ChatUploadResponse(BaseModel):
    """Response returned when creating a chat session from a contract."""
    session_id: str
    clause_count: int
    high_risk_count: int
    summary: str
    agreement_type: str
    user_type: str


class ChatAskRequest(BaseModel):
    """Chat question payload."""
    session_id: str
    question: str
    selected_clause_index: Optional[int] = None
    agreement_type: Optional[str] = None
    user_type: Optional[str] = None


class Citation(BaseModel):
    """Source citation for chatbot responses."""
    clause_index: int
    risk_level: str
    relevance_score: float
    snippet: str


class ChatMessage(BaseModel):
    """Single message in chat history."""
    role: str
    content: str
    confidence: Optional[float] = None
    fallback_used: bool = False
    citations: List[Citation] = []


class ChatAskResponse(BaseModel):
    """Assistant response for a user question."""
    session_id: str
    answer: str
    confidence: float
    fallback_used: bool
    citations: List[Citation]
    history: List[ChatMessage]
    agreement_type: Optional[str] = None
    user_type: Optional[str] = None


class ChatSessionSummary(BaseModel):
    """Lightweight session metadata for history lists."""
    session_id: str
    file_name: str
    summary: str
    clause_count: int
    high_risk_count: int
    agreement_type: Optional[str] = None
    user_type: Optional[str] = None
    created_at: float
    updated_at: float


class ChatSessionsResponse(BaseModel):
    """Recent chat sessions."""
    sessions: List[ChatSessionSummary]


class ChatSessionDetailResponse(BaseModel):
    """Full payload needed to restore a prior session in the UI."""
    session_id: str
    file_name: str
    summary: str
    agreement_type: Optional[str] = None
    user_type: Optional[str] = None
    results: List[ClauseResult]
    history: List[ChatMessage]
    created_at: float
    updated_at: float


class AnalyzeTextRequest(BaseModel):
    """Raw contract text payload for direct analysis without PDF upload."""
    text: str
    title: Optional[str] = None
    agreement_type: str = DEFAULT_CONTEXT_AGREEMENT_TYPE
    user_type: str = DEFAULT_CONTEXT_USER_TYPE


class DeleteSessionResponse(BaseModel):
    """Confirmation payload returned when deleting a chat session."""
    deleted: bool
    session_id: str


MAX_RAW_TEXT_CHARS = 200_000


# Health check endpoint
@app.get("/health", response_model=HealthResponse)
async def health_check():
    """
    Health check endpoint.
    
    Returns:
        Status message indicating the API is operational
    """
    model_info = get_model_service_status()
    model_status = model_info.get("status", "unknown")
    db_ready = is_db_ready()
    overall = "ok" if model_status in ["ready", "disabled", "loading"] and db_ready else "degraded"

    # Opportunistic cleanup of old sessions.
    cleanup_expired_sessions(CHAT_SESSION_TTL_SEC)

    return HealthResponse(
        status=overall,
        api="ready",
        model_server=model_status,
        chatbot_db="ready" if db_ready else "error",
        model_server_url=str(model_info.get("url", "")),
        llm_provider=str(model_info.get("provider", "groq")),
        llm_model=str(model_info.get("model", "")),
        timestamp=datetime.now(timezone.utc).isoformat(),
    )


@app.get("/metadata/agreement-options", response_model=AgreementOptionsResponse)
async def get_agreement_options() -> AgreementOptionsResponse:
    """Return allowed agreement types and role options for UI selection."""
    options = [
        AgreementOption(agreement_type=agreement_type, user_types=user_types)
        for agreement_type, user_types in get_agreement_type_user_type_map().items()
    ]
    return AgreementOptionsResponse(options=options)


def _build_clause_results(analyses: List[Dict[str, Any]]) -> List[ClauseResult]:
    """Convert internal pipeline clause analyses into API ClauseResult models."""
    return [
        ClauseResult(
            clause=analysis.get("clause_text", ""),
            risk_level=analysis.get("risk_level", "UNKNOWN"),
            explanation=analysis.get("explanation", ""),
            similar_clauses=[
                SimilarClause(
                    text=sc.get("text", ""),
                    score=float(sc.get("score", 0.0)),
                    severity=sc.get("severity", "unknown"),
                    clause_type=sc.get("clause_type", "unknown"),
                    match_id=sc.get("match_id") or None,
                    rule_id=sc.get("rule_id") or None,
                    rule_name=sc.get("rule_name") or None,
                )
                for sc in analysis.get("similar_clauses", [])
            ],
        )
        for analysis in analyses
    ]


async def _analyze_uploaded_pdf(
    file: UploadFile,
    agreement_type: str,
    user_type: str,
    error_prefix: str = "Contract analysis failed",
) -> Tuple[str, str, str, List[Dict[str, Any]]]:
    """Validate an uploaded PDF, run the analysis pipeline, and clean up temp files."""
    filename = (file.filename or "").strip()
    if not filename.lower().endswith(".pdf"):
        logger.warning(f"Invalid file type: {file.filename}")
        raise HTTPException(
            status_code=400,
            detail="Only PDF files are accepted. Please upload a .pdf file.",
        )

    try:
        resolved_agreement_type, resolved_user_type = validate_agreement_selection(agreement_type, user_type)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    temp_path = None
    try:
        content = await file.read()
        if not content:
            raise HTTPException(status_code=400, detail="Uploaded PDF file is empty.")

        with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as temp_file:
            temp_path = temp_file.name
            temp_file.write(content)

        logger.info(f"Saved upload to temporary file: {temp_path}")

        if not validate_pdf(temp_path):
            logger.warning("PDF validation failed for uploaded file: %s", filename)
            raise HTTPException(
                status_code=400,
                detail="Invalid or corrupted PDF file.",
            )

        logger.info("Starting contract analysis pipeline...")
        analyses = analyze_contract(
            temp_path,
            verbose=False,
            agreement_type=resolved_agreement_type,
            user_type=resolved_user_type,
        )
        logger.info(f"Analysis complete: {len(analyses)} clauses analyzed")
        return filename, resolved_agreement_type, resolved_user_type, analyses
    except HTTPException:
        raise
    except Exception as exc:
        logger.error("%s: %s", error_prefix, exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"{error_prefix}: {str(exc)}")
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
                logger.info(f"Cleaned up temporary file: {temp_path}")
            except Exception as cleanup_exc:
                logger.warning(f"Failed to delete temporary file: {cleanup_exc}")


# Main analysis endpoint
@app.post("/analyze", response_model=AnalysisResponse)
async def analyze_contract_endpoint(
    file: UploadFile = File(...),
    agreement_type: str = Form(DEFAULT_CONTEXT_AGREEMENT_TYPE),
    user_type: str = Form(DEFAULT_CONTEXT_USER_TYPE),
):
    """
    Analyze a contract PDF for risky clauses.
    
    This endpoint:
    1. Validates the uploaded file is a PDF
    2. Saves it to a temporary location
    3. Runs the analysis pipeline
    4. Returns structured risk results
    5. Cleans up the temporary file
    
    Args:
        file: Uploaded PDF file (multipart/form-data with field name "file")
        
    Returns:
        JSON response with analysis results:
        {
            "results": [
                {
                    "clause": "Contract clause text",
                    "risk_level": "HIGH" | "MEDIUM" | "LOW",
                    "explanation": "Risk explanation"
                },
                ...
            ]
        }
        
    Raises:
        HTTPException 400: If file is not a PDF or is invalid
        HTTPException 500: If analysis pipeline fails
        
    Example:
        curl -X POST http://localhost:8000/analyze \\
             -F "file=@contract.pdf"
    """
    logger.info(f"Received upload: {file.filename}")
    filename, resolved_agreement_type, resolved_user_type, analyses = await _analyze_uploaded_pdf(
        file,
        agreement_type,
        user_type,
        error_prefix="Contract analysis failed",
    )

    results = _build_clause_results(analyses)
    session_summary = build_summary(analyses)
    session_id = create_session(filename or "uploaded_contract.pdf", analyses, session_summary)

    return AnalysisResponse(
        results=results,
        session_id=session_id,
        agreement_type=resolved_agreement_type,
        user_type=resolved_user_type,
    )


@app.post("/analyze-text", response_model=AnalysisResponse)
async def analyze_contract_text_endpoint(payload: AnalyzeTextRequest):
    """Analyze raw contract text for risky clauses and open a persistent chat session."""
    raw_text = (payload.text or "").strip()
    if not raw_text:
        raise HTTPException(status_code=400, detail="Contract text cannot be empty.")
    if len(raw_text) > MAX_RAW_TEXT_CHARS:
        raise HTTPException(
            status_code=400,
            detail=f"Contract text is too long (max {MAX_RAW_TEXT_CHARS} characters).",
        )

    try:
        resolved_agreement_type, resolved_user_type = validate_agreement_selection(
            payload.agreement_type,
            payload.user_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    try:
        analyses = analyze_contract_text(
            raw_text,
            verbose=False,
            agreement_type=resolved_agreement_type,
            user_type=resolved_user_type,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("Text contract analysis failed: %s", exc, exc_info=True)
        raise HTTPException(status_code=500, detail=f"Contract analysis failed: {str(exc)}")

    results = _build_clause_results(analyses)
    session_summary = build_summary(analyses)
    session_title = (payload.title or "").strip() or "pasted_contract.txt"
    session_id = create_session(session_title, analyses, session_summary)

    return AnalysisResponse(
        results=results,
        session_id=session_id,
        agreement_type=resolved_agreement_type,
        user_type=resolved_user_type,
    )


# Summary endpoint
@app.post("/summarize", response_model=SummaryResponse)
async def summarize_contract_endpoint(
    file: UploadFile = File(...),
    agreement_type: str = Form(DEFAULT_CONTEXT_AGREEMENT_TYPE),
    user_type: str = Form(DEFAULT_CONTEXT_USER_TYPE),
):
    """
    Generate a summary of contract analysis results.
    
    This endpoint:
    1. Validates the uploaded file is a PDF
    2. Saves it to a temporary location
    3. Runs the analysis pipeline
    4. Generates a comprehensive summary
    5. Cleans up the temporary file
    
    Args:
        file: Uploaded PDF file (multipart/form-data with field name "file")
        
    Returns:
        JSON response with contract summary:
        {
            "summary": "Comprehensive summary text..."
        }
        
    Raises:
        HTTPException 400: If file is not a PDF or is invalid
        HTTPException 500: If analysis or summarization fails
        
    Example:
        curl -X POST http://localhost:8000/summarize \\
             -F "file=@contract.pdf"
    """
    logger.info(f"Received upload for summarization: {file.filename}")
    _, _, _, analyses = await _analyze_uploaded_pdf(
        file,
        agreement_type,
        user_type,
        error_prefix="Contract summarization failed",
    )

    try:
        logger.info("Generating contract summary...")
        summary = summarize_contract_analysis(analyses)
        logger.info("Summary generation complete")
        return SummaryResponse(summary=summary)
    except Exception as exc:
        logger.error(f"Summarization pipeline failed: {exc}", exc_info=True)
        raise HTTPException(
            status_code=500,
            detail=f"Contract summarization failed: {str(exc)}",
        )


@app.post("/chat/upload", response_model=ChatUploadResponse)
async def upload_for_chat_endpoint(
    file: UploadFile = File(...),
    agreement_type: str = Form(DEFAULT_CONTEXT_AGREEMENT_TYPE),
    user_type: str = Form(DEFAULT_CONTEXT_USER_TYPE),
):
    """Upload a PDF, analyze it, and create a persistent chatbot session."""
    filename, resolved_agreement_type, resolved_user_type, analyses = await _analyze_uploaded_pdf(
        file,
        agreement_type,
        user_type,
        error_prefix="Chat bootstrap failed",
    )

    summary = build_summary(analyses)
    session_id = create_session(filename or "uploaded_contract.pdf", analyses, summary)
    high_risk_count = len([a for a in analyses if a.get("risk_level") == "HIGH"])

    return ChatUploadResponse(
        session_id=session_id,
        clause_count=len(analyses),
        high_risk_count=high_risk_count,
        summary=summary,
        agreement_type=resolved_agreement_type,
        user_type=resolved_user_type,
    )


@app.post("/chat/ask", response_model=ChatAskResponse)
async def ask_chat_question(payload: ChatAskRequest):
    """Answer a user question from a previously analyzed contract session."""
    question = (payload.question or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="Question cannot be empty.")
    if len(question) > CHAT_MAX_QUESTION_CHARS:
        raise HTTPException(status_code=400, detail=f"Question is too long (max {CHAT_MAX_QUESTION_CHARS} chars).")

    cleanup_expired_sessions(CHAT_SESSION_TTL_SEC)
    session = get_session(payload.session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Chat session not found or expired.")

    analyses = session.get("analyses", []) or []
    inferred_agreement_type = payload.agreement_type or (
        str(analyses[0].get("agreement_type", DEFAULT_CONTEXT_AGREEMENT_TYPE))
        if analyses else DEFAULT_CONTEXT_AGREEMENT_TYPE
    )
    inferred_user_type = payload.user_type or (
        str(analyses[0].get("user_type", DEFAULT_CONTEXT_USER_TYPE))
        if analyses else DEFAULT_CONTEXT_USER_TYPE
    )

    try:
        agreement_type, user_type = validate_agreement_selection(inferred_agreement_type, inferred_user_type)
    except ValueError as exc:
        if payload.agreement_type or payload.user_type:
            raise HTTPException(status_code=400, detail=str(exc))
        agreement_type = DEFAULT_CONTEXT_AGREEMENT_TYPE
        user_type = DEFAULT_CONTEXT_USER_TYPE

    history = get_messages(payload.session_id, limit=30)

    add_message(payload.session_id, "user", question)
    answer_payload = answer_contract_question(
        question=question,
        analyses=analyses,
        summary=session["summary"],
        chat_history=history,
        selected_clause_index=payload.selected_clause_index,
        agreement_type=agreement_type,
        user_type=user_type,
    )

    add_message(
        payload.session_id,
        "assistant",
        answer_payload["answer"],
        confidence=float(answer_payload.get("confidence", 0.0)),
        fallback_used=bool(answer_payload.get("fallback_used", False)),
        citations=answer_payload.get("citations", []),
    )
    touch_session(payload.session_id)

    fresh_history = get_messages(payload.session_id, limit=30)
    return ChatAskResponse(
        session_id=payload.session_id,
        answer=answer_payload["answer"],
        confidence=float(answer_payload.get("confidence", 0.0)),
        fallback_used=bool(answer_payload.get("fallback_used", False)),
        citations=[Citation(**c) for c in answer_payload.get("citations", [])],
        history=[
            ChatMessage(
                role=m["role"],
                content=m["content"],
                confidence=m.get("confidence"),
                fallback_used=bool(m.get("fallback_used", False)),
                citations=[Citation(**c) for c in m.get("citations", [])],
            )
            for m in fresh_history
        ],
        agreement_type=agreement_type,
        user_type=user_type,
    )


@app.get("/chat/sessions", response_model=ChatSessionsResponse)
async def get_chat_sessions(limit: int = 25):
    """List recent chat sessions to populate the frontend history tab."""
    cleanup_expired_sessions(CHAT_SESSION_TTL_SEC)
    sessions = list_sessions(limit=limit)
    return ChatSessionsResponse(
        sessions=[
            ChatSessionSummary(
                session_id=s["session_id"],
                file_name=s["file_name"],
                summary=s.get("summary", ""),
                clause_count=int(s.get("clause_count", 0)),
                high_risk_count=int(s.get("high_risk_count", 0)),
                agreement_type=s.get("agreement_type"),
                user_type=s.get("user_type"),
                created_at=float(s.get("created_at", 0.0)),
                updated_at=float(s.get("updated_at", 0.0)),
            )
            for s in sessions
        ]
    )


@app.get("/chat/sessions/{session_id}", response_model=ChatSessionDetailResponse)
async def get_chat_session_detail(session_id: str):
    """Fetch a stored session with full analysis and chat history."""
    cleanup_expired_sessions(CHAT_SESSION_TTL_SEC)
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Chat session not found or expired.")

    analyses = session.get("analyses", []) or []
    fresh_history = get_messages(session_id, limit=30)

    results = _build_clause_results(analyses)

    agreement_type = None
    user_type = None
    if analyses:
        agreement_type = analyses[0].get("agreement_type")
        user_type = analyses[0].get("user_type")

    touch_session(session_id)

    return ChatSessionDetailResponse(
        session_id=session_id,
        file_name=session.get("file_name") or "uploaded_contract.pdf",
        summary=session.get("summary", ""),
        agreement_type=agreement_type,
        user_type=user_type,
        results=results,
        history=[
            ChatMessage(
                role=m["role"],
                content=m["content"],
                confidence=m.get("confidence"),
                fallback_used=bool(m.get("fallback_used", False)),
                citations=[Citation(**c) for c in m.get("citations", [])],
            )
            for m in fresh_history
        ],
        created_at=float(session.get("created_at", 0.0)),
        updated_at=float(session.get("updated_at", 0.0)),
    )


@app.delete("/chat/sessions/{session_id}", response_model=DeleteSessionResponse)
async def delete_chat_session_endpoint(session_id: str):
    """Delete a stored chat session and all associated messages."""
    if not delete_session(session_id):
        raise HTTPException(status_code=404, detail="Chat session not found or expired.")
    return DeleteSessionResponse(deleted=True, session_id=session_id)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
