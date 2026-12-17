import json
import os
import smtplib
import uuid
from datetime import datetime, timezone
from email.mime.text import MIMEText

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from dotenv import load_dotenv
from flask import Flask, jsonify, redirect, render_template, request, url_for

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("FLASK_SECRET_KEY", "careconnect-dev-secret-key")

# ---------------------------------------------------------------------------
# AWS & Service Configuration
# ---------------------------------------------------------------------------
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")
DYNAMODB_SESSIONS_TABLE = os.getenv("DYNAMODB_SESSIONS_TABLE", "CareConnect_TriageSessions")
DYNAMODB_HISTORY_TABLE = os.getenv("DYNAMODB_HISTORY_TABLE", "CareConnect_ConversationHistory")
DYNAMODB_ALERTS_TABLE = os.getenv("DYNAMODB_ALERTS_TABLE", "CareConnect_EmergencyAlerts")

SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "")
BEDROCK_MODEL_ID = os.getenv("BEDROCK_MODEL_ID", "anthropic.claude-3-haiku-20240307-v1:0")
LEX_BOT_ID = os.getenv("LEX_BOT_ID", "")
LEX_BOT_ALIAS_ID = os.getenv("LEX_BOT_ALIAS_ID", "")
LEX_LOCALE_ID = os.getenv("LEX_LOCALE_ID", "en_US")

SMTP_HOST = os.getenv("SMTP_HOST", "smtp.gmail.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "587"))
SMTP_USER = os.getenv("SMTP_USER", "")
SMTP_PASSWORD = os.getenv("SMTP_PASSWORD", "")
STAFF_ALERT_EMAIL = os.getenv("STAFF_ALERT_EMAIL", "")

# In-memory fallback stores for local testing when AWS DynamoDB is unavailable
LOCAL_SESSIONS = {}
LOCAL_HISTORY = {}
LOCAL_ALERTS = []


def get_aws_client(service_name):
    """Create a Boto3 client using environment or IAM role credentials."""
    return boto3.client(service_name, region_name=AWS_REGION)


def get_dynamodb_table(table_name):
    """Return a Boto3 DynamoDB Table resource."""
    dynamodb = boto3.resource("dynamodb", region_name=AWS_REGION)
    return dynamodb.Table(table_name)


# ---------------------------------------------------------------------------
# Custom Rule-Based NLP Engine
# ---------------------------------------------------------------------------
CRITICAL_KEYWORDS = {
    "chest pain": ["chest pain", "tightness in chest", "chest pressure", "heart pain"],
    "heart attack": ["heart attack", "cardiac arrest", "myocardial"],
    "stroke": ["stroke", "face drooping", "slurred speech", "arm weakness", "sudden numbness"],
    "breathing difficulties": [
        "shortness of breath",
        "can't breathe",
        "cannot breathe",
        "difficulty breathing",
        "trouble breathing",
        "wheezing severely",
        "gasping for air",
    ],
    "severe injuries": [
        "severe bleeding",
        "heavy bleeding",
        "unconscious",
        "passed out",
        "head injury",
        "broken bone",
        "deep wound",
        "severe burn",
    ],
}

HIGH_KEYWORDS = [
    "high fever",
    "persistent vomiting",
    "severe headache",
    "dizziness",
    "fainting",
    "severe abdominal pain",
    "allergic reaction",
    "swelling",
]

MODERATE_KEYWORDS = [
    "fever",
    "cough",
    "sore throat",
    "nausea",
    "headache",
    "body ache",
    "fatigue",
    "rash",
    "ear pain",
]


def analyze_symptoms_rule_based(text):
    """
    Analyze patient message using custom rule-based NLP.
    Returns (severity, detected_symptoms, is_emergency).
    """
    lowered = text.lower()
    detected = []

    for condition, phrases in CRITICAL_KEYWORDS.items():
        if any(phrase in lowered for phrase in phrases):
            detected.append(condition)

    if detected:
        return "CRITICAL", detected, True

    for kw in HIGH_KEYWORDS:
        if kw in lowered:
            detected.append(kw)
    if detected:
        return "HIGH", detected, False

    for kw in MODERATE_KEYWORDS:
        if kw in lowered:
            detected.append(kw)
    if detected:
        return "MODERATE", detected, False

    return "LOW", ["general inquiry"], False


# ---------------------------------------------------------------------------
# Amazon Lex v2 & Amazon Bedrock Integrations (with Fallback)
# ---------------------------------------------------------------------------
def call_lex_v2(session_id, user_message):
    """Optional Amazon Lex v2 intent recognition."""
    if not (LEX_BOT_ID and LEX_BOT_ALIAS_ID):
        return None
    try:
        lex_client = get_aws_client("lexv2-runtime")
        response = lex_client.recognize_text(
            botId=LEX_BOT_ID,
            botAliasId=LEX_BOT_ALIAS_ID,
            localeId=LEX_LOCALE_ID,
            sessionId=session_id,
            text=user_message,
        )
        intent = response.get("sessionState", {}).get("intent", {}).get("name")
        return intent
    except (BotoCoreError, ClientError, Exception):
        return None


def get_fallback_guidance(severity, symptoms):
    """Predefined fallback medical guidance when AI services are unavailable."""
    symptom_list = ", ".join(symptoms)
    if severity == "CRITICAL":
        return (
            f"EMERGENCY ALERT: Critical symptoms detected ({symptom_list}). "
            "Please call emergency services (911) or go to the nearest emergency room immediately. "
            "Our medical staff has been notified and is reviewing your case."
        )
    if severity == "HIGH":
        return (
            f"High-priority symptoms detected ({symptom_list}). "
            "You should seek urgent medical evaluation today at an urgent care clinic or emergency department. "
            "Monitor your symptoms closely and seek immediate care if they worsen."
        )
    if severity == "MODERATE":
        return (
            f"Moderate symptoms noted ({symptom_list}). "
            "Rest, stay hydrated, and consider scheduling a telehealth or primary care appointment. "
            "Let me know how long you have had these symptoms or if you have any other concerns."
        )
    return (
        "Thank you for sharing. Please describe your main symptoms, how long they have lasted, "
        "and their severity (mild, moderate, or severe) so I can provide better guidance."
    )


def call_bedrock_guidance(patient_info, history, user_message, severity, symptoms):
    """Generate contextual medical guidance using Amazon Bedrock, with fallback."""
    try:
        bedrock = get_aws_client("bedrock-runtime")
        history_text = "\n".join(
            f"{m['role'].capitalize()}: {m['message']}" for m in history[-6:]
        )
        prompt = (
            "You are CareConnect AI, a helpful, empathetic medical triage assistant. "
            "Provide concise, safe triage guidance (2-4 sentences). Never diagnose definitively. "
            f"Patient: {patient_info.get('name', 'Patient')}, Age: {patient_info.get('age', 'N/A')}.\n"
            f"Detected Severity: {severity}. Detected Symptoms: {', '.join(symptoms)}.\n"
            f"Recent Conversation:\n{history_text}\n"
            f"Patient's Latest Message: {user_message}\n"
            "Response:"
        )

        body = json.dumps(
            {
                "anthropic_version": "bedrock-2023-05-31",
                "max_tokens": 220,
                "messages": [{"role": "user", "content": prompt}],
            }
        )
        response = bedrock.invoke_model(modelId=BEDROCK_MODEL_ID, body=body)
        payload = json.loads(response["body"].read())
        content = payload.get("content", [])
        if content and isinstance(content, list):
            return content[0].get("text", "").strip(), "Amazon Bedrock"
    except (BotoCoreError, ClientError, Exception):
        pass

    return get_fallback_guidance(severity, symptoms), "Fallback Guidance Engine"


# ---------------------------------------------------------------------------
# Emergency Escalation: Amazon SNS + SMTP Email
# ---------------------------------------------------------------------------
def send_emergency_alerts(session_id, patient_info, symptoms, severity, user_message):
    """Send automated alerts via Amazon SNS and SMTP when critical symptoms are found."""
    alert_id = str(uuid.uuid4())[:8].upper()
    timestamp = datetime.now(timezone.utc).isoformat()
    subject = f"[CARECONNECT CRITICAL ALERT] Session {session_id} - {', '.join(symptoms)}"
    body_text = (
        f"CRITICAL PATIENT TRIAGE ALERT\n"
        f"Alert ID: {alert_id}\n"
        f"Session ID: {session_id}\n"
        f"Patient: {patient_info.get('name', 'Unknown')} (Age: {patient_info.get('age', 'N/A')})\n"
        f"Contact: {patient_info.get('contact', 'N/A')}\n"
        f"Severity: {severity}\n"
        f"Detected Symptoms: {', '.join(symptoms)}\n"
        f"Patient Message: {user_message}\n"
        f"Timestamp: {timestamp}\n"
    )

    sns_status = "Skipped (SNS_TOPIC_ARN not set)"
    if SNS_TOPIC_ARN:
        try:
            sns = get_aws_client("sns")
            sns.publish(TopicArn=SNS_TOPIC_ARN, Subject=subject[:100], Message=body_text)
            sns_status = "Sent"
        except (BotoCoreError, ClientError, Exception) as exc:
            sns_status = f"Failed ({exc})"

    smtp_status = "Skipped (SMTP not configured)"
    if SMTP_USER and SMTP_PASSWORD and STAFF_ALERT_EMAIL:
        try:
            msg = MIMEText(body_text)
            msg["Subject"] = subject
            msg["From"] = SMTP_USER
            msg["To"] = STAFF_ALERT_EMAIL
            with smtplib.SMTP(SMTP_HOST, SMTP_PORT, timeout=10) as server:
                server.starttls()
                server.login(SMTP_USER, SMTP_PASSWORD)
                server.send_message(msg)
            smtp_status = "Sent"
        except Exception as exc:
            smtp_status = f"Failed ({exc})"

    alert_record = {
        "alert_id": alert_id,
        "session_id": session_id,
        "patient_name": patient_info.get("name", "Unknown"),
        "symptoms": symptoms,
        "severity": severity,
        "sns_status": sns_status,
        "smtp_status": smtp_status,
        "timestamp": timestamp,
    }

    try:
        table = get_dynamodb_table(DYNAMODB_ALERTS_TABLE)
        table.put_item(Item=alert_record)
    except (BotoCoreError, ClientError, Exception):
        LOCAL_ALERTS.insert(0, alert_record)

    return alert_record


# ---------------------------------------------------------------------------
# DynamoDB Persistence Helpers (with Local Fallback)
# ---------------------------------------------------------------------------
def save_session(session_data):
    try:
        table = get_dynamodb_table(DYNAMODB_SESSIONS_TABLE)
        table.put_item(Item=session_data)
    except (BotoCoreError, ClientError, Exception):
        LOCAL_SESSIONS[session_data["session_id"]] = session_data


def get_session(session_id):
    try:
        table = get_dynamodb_table(DYNAMODB_SESSIONS_TABLE)
        res = table.get_item(Key={"session_id": session_id})
        if "Item" in res:
            return res["Item"]
    except (BotoCoreError, ClientError, Exception):
        pass
    return LOCAL_SESSIONS.get(session_id)


def save_message(session_id, role, message, severity="LOW", symptoms=None):
    item = {
        "session_id": session_id,
        "message_timestamp": datetime.now(timezone.utc).isoformat(),
        "role": role,
        "message": message,
        "severity": severity,
        "symptoms": symptoms or [],
    }
    try:
        table = get_dynamodb_table(DYNAMODB_HISTORY_TABLE)
        table.put_item(Item=item)
    except (BotoCoreError, ClientError, Exception):
        LOCAL_HISTORY.setdefault(session_id, []).append(item)
    return item


def get_history(session_id):
    try:
        table = get_dynamodb_table(DYNAMODB_HISTORY_TABLE)
        res = table.query(
            KeyConditionExpression=boto3.dynamodb.conditions.Key("session_id").eq(session_id)
        )
        items = res.get("Items", [])
        if items:
            return sorted(items, key=lambda x: x["message_timestamp"])
    except (BotoCoreError, ClientError, Exception):
        pass
    return LOCAL_HISTORY.get(session_id, [])


def list_sessions():
    try:
        table = get_dynamodb_table(DYNAMODB_SESSIONS_TABLE)
        items = table.scan().get("Items", [])
        if items:
            return sorted(items, key=lambda x: x.get("updated_at", ""), reverse=True)
    except (BotoCoreError, ClientError, Exception):
        pass
    return sorted(LOCAL_SESSIONS.values(), key=lambda x: x.get("updated_at", ""), reverse=True)


def list_alerts():
    try:
        table = get_dynamodb_table(DYNAMODB_ALERTS_TABLE)
        items = table.scan().get("Items", [])
        if items:
            return sorted(items, key=lambda x: x.get("timestamp", ""), reverse=True)
    except (BotoCoreError, ClientError, Exception):
        pass
    return LOCAL_ALERTS


# ---------------------------------------------------------------------------
# Flask Routes
# ---------------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html")


@app.route("/start_triage", methods=["POST"])
def start_triage():
    session_id = str(uuid.uuid4())[:8].upper()
    now = datetime.now(timezone.utc).isoformat()
    session_data = {
        "session_id": session_id,
        "name": request.form.get("name", "Anonymous").strip() or "Anonymous",
        "age": request.form.get("age", "N/A").strip() or "N/A",
        "contact": request.form.get("contact", "N/A").strip() or "N/A",
        "severity": "LOW",
        "symptoms": [],
        "status": "Active",
        "created_at": now,
        "updated_at": now,
    }
    save_session(session_data)
    save_message(
        session_id,
        "assistant",
        f"Hello {session_data['name']}! I am CareConnect AI. Please describe the symptoms you are experiencing today.",
        severity="LOW",
    )
    return redirect(url_for("triage", session_id=session_id))


@app.route("/triage/<session_id>")
def triage(session_id):
    session_data = get_session(session_id)
    if not session_data:
        return redirect(url_for("index"))
    history = get_history(session_id)
    return render_template("triage.html", session=session_data, history=history)


@app.route("/api/chat", methods=["POST"])
def api_chat():
    data = request.get_json(silent=True) or {}
    session_id = data.get("session_id", "")
    user_message = (data.get("message") or "").strip()

    if not session_id or not user_message:
        return jsonify({"error": "session_id and message are required."}), 400

    session_data = get_session(session_id)
    if not session_data:
        return jsonify({"error": "Session not found."}), 404

    # 1. Rule-based NLP analysis
    severity, symptoms, is_emergency = analyze_symptoms_rule_based(user_message)

    # 2. Optional Amazon Lex v2 intent check
    lex_intent = call_lex_v2(session_id, user_message)

    # 3. Save user message
    save_message(session_id, "user", user_message, severity=severity, symptoms=symptoms)
    history = get_history(session_id)

    # 4. Generate guidance via Amazon Bedrock or Fallback
    reply_text, engine_used = call_bedrock_guidance(
        session_data, history, user_message, severity, symptoms
    )

    # 5. Escalate if CRITICAL
    alert_record = None
    if is_emergency:
        alert_record = send_emergency_alerts(
            session_id, session_data, symptoms, severity, user_message
        )

    # 6. Update session & save assistant reply
    existing_symptoms = set(session_data.get("symptoms", []))
    existing_symptoms.update(s for s in symptoms if s != "general inquiry")
    session_data["symptoms"] = list(existing_symptoms)
    session_data["severity"] = severity
    session_data["status"] = "Escalated" if is_emergency else "Active"
    session_data["updated_at"] = datetime.now(timezone.utc).isoformat()
    save_session(session_data)

    save_message(session_id, "assistant", reply_text, severity=severity, symptoms=symptoms)

    return jsonify(
        {
            "reply": reply_text,
            "severity": severity,
            "symptoms": symptoms,
            "is_emergency": is_emergency,
            "engine_used": engine_used,
            "lex_intent": lex_intent,
            "alert": alert_record,
        }
    )


@app.route("/dashboard")
def dashboard():
    sessions = list_sessions()
    alerts = list_alerts()
    config_status = {
        "aws_region": AWS_REGION,
        "sns_configured": bool(SNS_TOPIC_ARN),
        "smtp_configured": bool(SMTP_USER and SMTP_PASSWORD and STAFF_ALERT_EMAIL),
        "lex_configured": bool(LEX_BOT_ID and LEX_BOT_ALIAS_ID),
    }
    return render_template(
        "dashboard.html", sessions=sessions, alerts=alerts, config_status=config_status
    )


if __name__ == "__main__":
    port = int(os.getenv("PORT", "5000"))
    app.run(host="0.0.0.0", port=port, debug=True)
