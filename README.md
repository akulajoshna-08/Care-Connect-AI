# CareConnect AI — AI-Powered Patient Triage Platform

CareConnect AI is a web-based, AI-powered patient triage platform designed to analyze patient-reported symptoms through a real-time conversational chatbot. It combines **Python Flask**, **Amazon Bedrock**, **Amazon Lex v2**, and a **custom rule-based NLP engine** to identify symptoms, classify emergency severity, and generate contextual medical guidance.

When critical conditions (such as chest pain, stroke, heart attack, breathing difficulties, or severe injuries) are detected, CareConnect AI automatically escalates the case by sending **Amazon SNS** notifications and **SMTP email alerts** to medical staff, while persisting session data, multi-turn conversation history, and emergency alerts in **Amazon DynamoDB**.

---

## 1. Key Features

- **Real-Time Conversational Triage Chatbot**: Multi-turn symptom intake with instant severity classification (`CRITICAL`, `HIGH`, `MODERATE`, `LOW`).
- **Hybrid AI + Rule-Based NLP Engine**:
  - Custom rule-based NLP engine for deterministic critical symptom detection (chest pain, stroke, heart attack, breathing difficulties, severe injuries).
  - **Amazon Lex v2** integration for intent and slot recognition.
  - **Amazon Bedrock** integration for contextual medical guidance.
  - **Predefined Fallback Guidance** when AWS AI services are unavailable or running in local demo mode.
- **Automated Emergency Escalation**:
  - **Amazon SNS** topic notifications for real-time staff alerts.
  - **SMTP Email Alerts** sent automatically to on-call medical staff.
- **Persistent Multi-Turn History & Staff Dashboard**:
  - **Amazon DynamoDB** storage for triage sessions, conversation history, and emergency alerts.
  - Staff dashboard (`/dashboard`) to monitor active triage cases and emergency escalations.

---

## 2. Project Folder Structure

```text
Care connect-AI/
├── app.py                  # Complete Python Flask backend & Boto3 AWS integrations
├── requirements.txt        # Python dependencies
├── .env.example            # Sample environment variables for AWS & SMTP
├── README.md               # Complete project documentation & AWS setup guide
└── templates/              # All HTML files (with inline CSS & JavaScript)
    ├── index.html          # Landing page & patient intake form
    ├── triage.html         # Real-time conversational AI triage chatbot
    └── dashboard.html      # Medical staff triage & emergency alerts dashboard
```

> **Note:** All CSS and JavaScript are embedded directly inside the HTML files in `templates/`. There is no separate `static/` folder.

---

## 3. DynamoDB Database Design

CareConnect AI uses **3 Amazon DynamoDB tables** to store triage sessions, multi-turn conversation history, and emergency alerts.

| Table Name | Partition Key (PK) | Sort Key (SK) | Purpose |
| :--- | :--- | :--- | :--- |
| `CareConnect_TriageSessions` | `session_id` (String) | *None* | Stores patient intake details, current severity, detected symptoms, and timestamps. |
| `CareConnect_ConversationHistory` | `session_id` (String) | `message_timestamp` (String) | Stores multi-turn chat messages (`user` / `assistant`), detected symptoms, and severity per turn. |
| `CareConnect_EmergencyAlerts` | `alert_id` (String) | *None* | Logs critical emergency escalations, patient info, triggered symptoms, and SNS/SMTP status. |

### How to Create the DynamoDB Tables Manually in AWS Console

1. Sign in to the **AWS Management Console** and open **Amazon DynamoDB**.
2. Ensure you are in your target region (e.g., `us-east-1`).
3. Click **Create table** and create each of the 3 tables below:
   - **Table 1:**
     - **Table name:** `CareConnect_TriageSessions`
     - **Partition key:** `session_id` (Type: `String`)
     - **Table settings:** Default settings (On-demand or Provisioned) -> Click **Create table**.
   - **Table 2:**
     - **Table name:** `CareConnect_ConversationHistory`
     - **Partition key:** `session_id` (Type: `String`)
     - **Sort key:** `message_timestamp` (Type: `String`)
     - **Table settings:** Default settings -> Click **Create table**.
   - **Table 3:**
     - **Table name:** `CareConnect_EmergencyAlerts`
     - **Partition key:** `alert_id` (Type: `String`)
     - **Table settings:** Default settings -> Click **Create table**.

---

## 4. AWS Services Setup Guide

### A. AWS IAM (Permissions)
Create an IAM User (for local development) or an IAM Role (for Amazon EC2) with permissions for:
- **AmazonDynamoDBFullAccess** (or scoped to `CareConnect_*` tables)
- **AmazonSNSFullAccess** (or `sns:Publish` on your alert topic)
- **AmazonBedrockFullAccess** (or `bedrock:InvokeModel`)
- **AmazonLexRunBotsOnly** (or `lex:RecognizeText` for Lex v2)

### B. Amazon SNS (Emergency Notifications)
1. Open **Amazon SNS** in the AWS Console.
2. Go to **Topics** -> **Create topic** (Type: **Standard**, Name: `CareConnect-Emergency-Alerts`).
3. Copy the **Topic ARN** (e.g., `arn:aws:sns:us-east-1:123456789012:CareConnect-Emergency-Alerts`) and set it as `SNS_TOPIC_ARN` in `.env`.
4. Create a **Subscription** (Protocol: **Email** or **SMS**) to receive alerts and confirm the subscription.

### C. Amazon Bedrock & Amazon Lex v2 (Optional AI Enhancement)
- **Amazon Bedrock**: Enable model access (e.g., `anthropic.claude-3-haiku-20240307-v1:0` or `amazon.titan-text-express-v1`) in the Bedrock console and set `BEDROCK_MODEL_ID` in `.env`.
- **Amazon Lex v2**: Create a Lex v2 bot for symptom intake and set `LEX_BOT_ID`, `LEX_BOT_ALIAS_ID`, and `LEX_LOCALE_ID` in `.env`.
- If Bedrock or Lex v2 are not configured, CareConnect AI automatically uses its **custom rule-based NLP engine** and **predefined fallback guidance**.

---

## 5. Local Setup & Running the Application

1. **Install dependencies:**
   ```bash
   pip install -r requirements.txt
   ```
2. **Configure environment variables (optional for local demo mode):**
   Copy `.env.example` to `.env` and fill in your AWS and SMTP credentials.
   ```bash
   cp .env.example .env
   ```
3. **Run the Flask application:**
   ```bash
   python app.py
   ```
4. **Open in your browser:**
   - Home / Intake: `http://127.0.0.1:5000/`
   - Staff Dashboard: `http://127.0.0.1:5000/dashboard`

---

## 6. Amazon EC2 Deployment Guide

1. **Launch an EC2 Instance**:
   - AMI: Ubuntu 22.04 LTS or Amazon Linux 2023.
   - Instance Type: `t2.micro` or `t3.small`.
   - Security Group: Allow inbound **SSH (22)**, **HTTP (80)**, and **Custom TCP (5000)** (if testing directly).
   - Attach the **IAM Role** created in Section 4A to the EC2 instance.
2. **Install Python & Dependencies on EC2**:
   ```bash
   sudo apt update && sudo apt install -y python3-pip python3-venv
   git clone <your-repo-url>
   cd "Care connect-AI"
   python3 -m venv venv
   source venv/bin/activate
   pip install -r requirements.txt
   ```
3. **Run with Gunicorn (Production)**:
   ```bash
   gunicorn -w 2 -b 0.0.0.0:5000 app:app
   ```
