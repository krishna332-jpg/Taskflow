from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form
from pydantic import BaseModel
import anthropic, os, json, io, time
from collections import defaultdict, deque
from database import User
from auth_utils import get_current_user

router = APIRouter()

# --- Limits (protect your Anthropic credits) ---
MAX_UPLOAD_BYTES = 5 * 1024 * 1024        # 5 MB
MAX_TEXT_CHARS = 20000                    # text accepted from the user
RATE_LIMIT_REQUESTS = 10                  # AI requests allowed per user...
RATE_LIMIT_WINDOW_SECONDS = 60 * 60       # ...per hour
ALLOWED_EXTENSIONS = (".pdf", ".txt", ".md")
AI_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")

_request_log = defaultdict(deque)  # user_id -> timestamps (in-memory; fine for a single server)

def check_rate_limit(user_id: int):
    now = time.time()
    log = _request_log[user_id]
    while log and now - log[0] > RATE_LIMIT_WINDOW_SECONDS:
        log.popleft()
    if len(log) >= RATE_LIMIT_REQUESTS:
        minutes = int((RATE_LIMIT_WINDOW_SECONDS - (now - log[0])) / 60) + 1
        raise HTTPException(status_code=429, detail=f"AI limit reached. Try again in about {minutes} min.")
    log.append(now)

def get_ai_tasks_from_text(project_name: str, content: str):
    api_key = os.getenv("ANTHROPIC_API_KEY")
    if not api_key:
        return [
            {"title": "Set up project structure", "description": "Initialize the repository and folder structure", "priority": "high"},
            {"title": "Design core layout", "description": "Create the main UI layout and navigation", "priority": "high"},
            {"title": "Build primary features", "description": "Implement the core functionality described", "priority": "medium"},
            {"title": "Add content and styling", "description": "Polish the visual design and content", "priority": "medium"},
            {"title": "Test and review", "description": "Test all features and fix any issues", "priority": "medium"},
            {"title": "Deploy and launch", "description": "Deploy to production and announce", "priority": "low"},
        ]
    client = anthropic.Anthropic(api_key=api_key)
    prompt = f"""You are a project planning AI. Based on the project name and description/content below, generate a practical task breakdown.

Project name: {project_name[:200]}
Content / description:
{content[:6000]}

Respond ONLY with valid JSON, no other text, in this exact format:
{{"tasks": [{{"title": "Short task heading", "description": "One sentence on exactly what to do", "priority": "high|medium|low"}}, ...]}}

Generate 6-10 tasks that are specific and actionable based on the actual content provided."""
    try:
        message = client.messages.create(model=AI_MODEL, max_tokens=1500, messages=[{"role": "user", "content": prompt}])
    except anthropic.APIError:
        raise HTTPException(status_code=502, detail="The AI service is unavailable right now. Please try again.")
    text = message.content[0].text.strip().replace("```json", "").replace("```", "").strip()
    try:
        data = json.loads(text)
        return data.get("tasks", [])
    except Exception:
        raise HTTPException(status_code=502, detail="AI response could not be parsed. Please try again.")

class AIGenerateRequest(BaseModel):
    project_name: str
    project_description: str = ""

@router.post("/generate-tasks")
def generate_tasks(req: AIGenerateRequest, current_user: User = Depends(get_current_user)):
    if len(req.project_description) > MAX_TEXT_CHARS:
        raise HTTPException(status_code=413, detail=f"Text is too long (max {MAX_TEXT_CHARS} characters).")
    check_rate_limit(current_user.id)
    tasks = get_ai_tasks_from_text(req.project_name, req.project_description)
    return {"tasks": tasks}

@router.post("/generate-from-file")
def generate_from_file(project_name: str = Form(...), file: UploadFile = File(...), current_user: User = Depends(get_current_user)):
    filename = (file.filename or "").lower()
    if not filename.endswith(ALLOWED_EXTENSIONS):
        raise HTTPException(status_code=400, detail="Unsupported file type. Upload a PDF, TXT or MD file.")
    raw = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(raw) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="File is too large (max 5 MB).")
    check_rate_limit(current_user.id)
    if filename.endswith(".pdf"):
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(raw))
            content = "\n".join([page.extract_text() or "" for page in reader.pages[:50]])
        except Exception:
            raise HTTPException(status_code=400, detail="Could not read this PDF. It may be scanned or damaged.")
    else:
        content = raw.decode("utf-8", errors="ignore")
    if not content.strip():
        raise HTTPException(status_code=400, detail="Could not extract any text from the uploaded file.")
    tasks = get_ai_tasks_from_text(project_name, content)
    return {"tasks": tasks}
