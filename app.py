import streamlit as st
import sqlite3
import os
import time
import random
import hashlib
from datetime import datetime, timezone
from typing import Optional

from owlready2 import get_ontology, sync_reasoner_pellet

# =========================================================
# CONFIG
# =========================================================

DB_PATH = "shape.db"
OWL_PATH = "GeometricShapeITS.owl"

# =========================================================
# DB HELPERS
# =========================================================

def hash_password(password: str) -> str:
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


@st.cache_resource
def get_connection():
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = get_connection()
    cur = conn.cursor()

    # Users table
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            full_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL,
            current_level TEXT DEFAULT 'beginner',
            total_questions INTEGER DEFAULT 0,
            correct_questions INTEGER DEFAULT 0,
            beginner_attempted INTEGER DEFAULT 0,
            beginner_correct INTEGER DEFAULT 0,
            intermediate_attempted INTEGER DEFAULT 0,
            intermediate_correct INTEGER DEFAULT 0,
            advanced_attempted INTEGER DEFAULT 0,
            advanced_correct INTEGER DEFAULT 0,
            avg_response_time REAL DEFAULT 0.0,
            created_at TEXT NOT NULL
        )
        """
    )

    # Attempts table
    cur.execute(
        """
        CREATE TABLE IF NOT EXISTS attempts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            difficulty TEXT NOT NULL,
            question_text TEXT NOT NULL,
            base_value REAL NOT NULL,
            height_value REAL NOT NULL,
            correct_answer REAL NOT NULL,
            student_answer TEXT NOT NULL,
            is_correct INTEGER NOT NULL,
            error_type TEXT,
            response_time REAL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(user_id) REFERENCES users(id)
        )
        """
    )

    conn.commit()


def normalize_email(email: str) -> str:
    return email.strip().lower()


def create_user(full_name, email, password):
    conn = get_connection()
    cur = conn.cursor()
    now = datetime.now(timezone.utc).isoformat()
    email = normalize_email(email)
    cur.execute(
        """
        INSERT INTO users (full_name, email, password_hash, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (full_name, email, hash_password(password), now),
    )
    conn.commit()


def get_user_by_email(email):
    conn = get_connection()
    cur = conn.cursor()
    email = normalize_email(email)
    cur.execute("SELECT * FROM users WHERE email = ?", (email,))
    return cur.fetchone()


def get_user_by_id(user_id):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute("SELECT * FROM users WHERE id = ?", (user_id,))
    return cur.fetchone()


def update_user_stats(user_id, difficulty, is_correct, response_time):
    conn = get_connection()
    cur = conn.cursor()

    user = get_user_by_id(user_id)
    if not user:
        return

    total = user["total_questions"] + 1
    correct = user["correct_questions"] + (1 if is_correct else 0)
    old_avg = user["avg_response_time"] or 0.0

    if user["total_questions"] == 0:
        new_avg = response_time
    else:
        new_avg = ((old_avg * user["total_questions"]) + response_time) / total

    # Update level-specific stats
    level_attempted = user[f"{difficulty}_attempted"] + 1
    level_correct = user[f"{difficulty}_correct"] + (1 if is_correct else 0)
    
    # Determine new level based on performance
    new_level = determine_new_level(user, difficulty, level_attempted, level_correct)

    cur.execute(
        f"""
        UPDATE users
        SET total_questions = ?, 
            correct_questions = ?, 
            avg_response_time = ?,
            {difficulty}_attempted = ?,
            {difficulty}_correct = ?,
            current_level = ?
        WHERE id = ?
        """,
        (total, correct, new_avg, level_attempted, level_correct, new_level, user_id),
    )
    conn.commit()


def determine_new_level(user, current_difficulty, new_attempted, new_correct):
    """Adaptive difficulty algorithm"""
    if new_attempted < 3:
        return user["current_level"]
    
    accuracy = new_correct / new_attempted if new_attempted > 0 else 0.0
    
    # Promote if accuracy >= 80% and at least 3 problems
    if accuracy >= 0.8 and new_attempted >= 3:
        if current_difficulty == "beginner":
            return "intermediate"
        elif current_difficulty == "intermediate":
            return "advanced"
    
    # Demote if accuracy < 40% and at least 3 problems
    if accuracy < 0.4 and new_attempted >= 3:
        if current_difficulty == "advanced":
            return "intermediate"
        elif current_difficulty == "intermediate":
            return "beginner"
    
    return user["current_level"]


def log_attempt(user_id, difficulty, question_text, base_value, height_value,
                correct_answer, student_answer, is_correct, error_type, response_time):
    conn = get_connection()
    cur = conn.cursor()
    now = datetime.now(timezone.utc).isoformat()
    cur.execute(
        """
        INSERT INTO attempts (
            user_id, difficulty, question_text, base_value, height_value,
            correct_answer, student_answer, is_correct,
            error_type, response_time, created_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id, difficulty, question_text, base_value, height_value,
            correct_answer, student_answer, 1 if is_correct else 0,
            error_type, response_time, now,
        ),
    )
    conn.commit()


def get_recent_attempts(user_id, limit=10):
    conn = get_connection()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT * FROM attempts
        WHERE user_id = ?
        ORDER BY created_at DESC
        LIMIT ?
        """,
        (user_id, limit),
    )
    return cur.fetchall()


# =========================================================
# AUTH SESSION
# =========================================================

def login_user_session(user_row):
    st.session_state["user_id"] = user_row["id"]
    st.session_state["user_email"] = user_row["email"]
    st.session_state["user_name"] = user_row["full_name"]


def logout_user_session():
    for key in ["user_id", "user_email", "user_name",
                "current_question", "last_result"]:
        st.session_state.pop(key, None)


def is_logged_in():
    return "user_id" in st.session_state


# =========================================================
# OWL / ITS REASONER – TRIANGLE AREA ONTOLOGY
# =========================================================

# Map Python error types to ontology misconception individuals
ERROR_TYPE_TO_MISCONCEPTION = {
    "forgot_divide_by_two": "ForgotDivideByTwo",
    "wrong_multiplication": "WrongMultiplication",
    "decimal_calculation_error": "DecimalCalculationError",
    "wrong_formula": "WrongFormula",
}

# Hint texts mapped to ontology Hint individuals
HINT_TEXT_BY_INDIVIDUAL = {
    "HintDivideByTwo": (
        "Remember: The area of a triangle is HALF the product of base and height. "
        "Don't forget to divide by 2!"
    ),
    "HintMultiplyFirst": (
        "First multiply the base by the height, then divide the result by 2."
    ),
    "HintDecimalCalculation": (
        "When working with decimals, be careful with your calculations. "
        "Use a calculator if needed and round to 2 decimal places."
    ),
    "HintCheckFormula": (
        "The formula for triangle area is: Area = (base × height) ÷ 2. "
        "Make sure you're using the correct formula."
    ),
    "HintStepByStep": (
        "Step 1: Multiply base × height. "
        "Step 2: Divide the result by 2. "
        "Step 3: Check your answer."
    ),
}


class ITSReasoner:
    """Ontology-based reasoning for triangle area ITS"""
    
    def __init__(self, owl_path: str):
        self.owl_path = owl_path
        self.onto = None
        self.load_ontology()

    def load_ontology(self):
        if not os.path.exists(self.owl_path):
            print(f"[WARNING] OWL file not found at {self.owl_path}")
            print(f"[INFO] App will continue with generic hints only.")
            self.onto = None
            return
        
        try:
            print(f"[INFO] Loading ontology from {self.owl_path}")
            self.onto = get_ontology(f"{self.owl_path}").load()
            try:
                with self.onto:
                    sync_reasoner_pellet(
                        infer_property_values=True,
                        infer_data_property_values=True,
                    )
                print("[INFO] ✅ Ontology loaded and reasoner initialized successfully.")
            except Exception as e:
                print(f"[WARNING] Pellet reasoner warning: {e}")
                print("[INFO] Ontology loaded without reasoner - hints will still work.")
        except Exception as e:
            print(f"[ERROR] Failed to load ontology: {e}")
            self.onto = None

    def _get_individual_by_name(self, name: Optional[str]):
        """Retrieve an individual from the ontology by name"""
        if not self.onto or not name:
            return None
        try:
            return self.onto[name]
        except KeyError:
            return None

    def get_misconception_individual(self, error_type: Optional[str]):
        """Map error type to ontology misconception individual"""
        owl_name = ERROR_TYPE_TO_MISCONCEPTION.get(error_type) if error_type else None
        return self._get_individual_by_name(owl_name)

    def _get_hints_from_misconception(self, misc_ind):
        """Extract hints from misconception individual via hasHint property"""
        if misc_ind is None or not self.onto:
            return []
        hints = []
        has_hint_attr = getattr(misc_ind, "hasHint", None)
        if has_hint_attr:
            for h in has_hint_attr:
                name = h.name
                if name in HINT_TEXT_BY_INDIVIDUAL:
                    hints.append(HINT_TEXT_BY_INDIVIDUAL[name])
        return hints

    def suggest_hint(self, error_type: Optional[str], difficulty: str):
        """Generate contextual hint based on error type and difficulty"""
        # Try to get hint from ontology
        misc_ind = self.get_misconception_individual(error_type)
        hints = self._get_hints_from_misconception(misc_ind)

        if hints:
            return hints[0]

        # Generic fallbacks based on error type
        if error_type == "forgot_divide_by_two":
            return (
                "You multiplied the base and height correctly, but forgot the final step! "
                "The area of a triangle is HALF of base × height. Divide your answer by 2."
            )
        elif error_type == "wrong_multiplication":
            return (
                "Check your multiplication of base × height. "
                "Make sure you're multiplying the correct values."
            )
        elif error_type == "decimal_calculation_error":
            return (
                "Be careful with decimal calculations. "
                "Multiply the decimals carefully, then divide by 2."
            )
        elif error_type == "wrong_formula":
            return (
                "Remember the formula: Area = (base × height) ÷ 2. "
                "You might be using a different formula."
            )

        # Difficulty-specific generic hints
        if difficulty == "advanced":
            return "Take your time with decimal calculations. Double-check each step."
        elif difficulty == "intermediate":
            return "Remember: multiply base × height, then divide by 2."
        else:
            return "Use the formula: Area = (base × height) ÷ 2"


@st.cache_resource
def get_reasoner():
    return ITSReasoner(OWL_PATH)


# =========================================================
# QUESTION GENERATION & EVALUATION
# =========================================================

DIFFICULTY_LEVELS = {
    "beginner": "🟢 Beginner",
    "intermediate": "🟡 Intermediate",
    "advanced": "🔴 Advanced",
}

STEP_BY_STEP_SOLUTIONS = {
    "beginner": [
        "**Step 1:** Write down the formula: Area = (base × height) ÷ 2",
        "**Step 2:** Substitute the given values into the formula",
        "**Step 3:** Multiply base × height",
        "**Step 4:** Divide the result by 2",
        "**Step 5:** Write your answer with units (square units)",
    ],
    "intermediate": [
        "**Step 1:** Identify the base and height values",
        "**Step 2:** Apply the formula: Area = (base × height) ÷ 2",
        "**Step 3:** Calculate base × height carefully",
        "**Step 4:** Divide by 2 to get the final answer",
        "**Step 5:** Verify by checking your multiplication and division",
    ],
    "advanced": [
        "**Step 1:** Note the decimal values for base and height",
        "**Step 2:** Multiply the decimals: base × height",
        "**Step 3:** Divide the product by 2",
        "**Step 4:** Round to 2 decimal places if needed",
        "**Step 5:** Double-check your decimal calculations",
    ],
}


def generate_question(difficulty: str):
    """Generate a triangle area problem based on difficulty level"""
    
    if difficulty == "beginner":
        base = random.randint(1, 10)
        height = random.randint(1, 10)
        area = (base * height) / 2
        question_text = f"Calculate the area of a triangle with base = {base} units and height = {height} units."
        
    elif difficulty == "intermediate":
        base = random.randint(10, 30)
        height = random.randint(10, 30)
        area = (base * height) / 2
        question_text = f"Calculate the area of a triangle with base = {base} units and height = {height} units."
        
    elif difficulty == "advanced":
        base = round(random.uniform(5.0, 25.0), 1)
        height = round(random.uniform(5.0, 25.0), 1)
        area = (base * height) / 2
        question_text = f"Calculate the area of a triangle with base = {base} units and height = {height} units."
    
    else:
        base = 5
        height = 4
        area = 10.0
        question_text = "Calculate the area of a triangle with base = 5 units and height = 4 units."

    st.session_state["current_question"] = {
        "difficulty": difficulty,
        "text": question_text,
        "base": base,
        "height": height,
        "correct_answer": area,
        "start_time": time.time(),
    }

    return question_text, difficulty, base, height, area


def evaluate_answer(student_answer: str):
    """Evaluate student answer and determine error type"""
    q = st.session_state.get("current_question")
    if not q:
        return (None,) * 9

    correct = q["correct_answer"]
    difficulty = q["difficulty"]
    question_text = q["text"]
    base = q["base"]
    height = q["height"]

    start_time = q.get("start_time")
    response_time = time.time() - start_time if start_time else 0.0

    # Parse student answer
    try:
        student_val = float(student_answer.strip())
    except ValueError:
        return (
            False, "invalid_input", 
            "Please enter a valid number.",
            question_text, correct, response_time,
            difficulty, base, height
        )

    # Check correctness with tolerance
    tolerance = 0.1
    is_correct = abs(student_val - correct) < tolerance

    # Determine error type for incorrect answers
    error_type = None
    if not is_correct:
        # Check if student forgot to divide by 2
        product = base * height
        if abs(student_val - product) < tolerance:
            error_type = "forgot_divide_by_two"
        # Check if student made multiplication error
        elif abs(student_val - correct) > product * 0.1:
            error_type = "wrong_multiplication"
        # Check for decimal calculation errors
        elif difficulty == "advanced":
            error_type = "decimal_calculation_error"
        else:
            error_type = "wrong_formula"

    # Get hint from reasoner
    reasoner = get_reasoner()
    hint = reasoner.suggest_hint(error_type, difficulty)

    return (
        is_correct,
        error_type,
        hint,
        question_text,
        correct,
        response_time,
        difficulty,
        base,
        height,
    )


# =========================================================
# UI PAGES
# =========================================================

def page_home():
    st.title("🔺 Triangle Area Intelligent Tutoring System")

    st.write(
        """
        Welcome to the **Triangle Area ITS** – an adaptive learning platform that helps you 
        master calculating the area of triangles!

        ### 📚 What You'll Learn:
        - **Formula:** Area = (base × height) ÷ 2
        - Apply the formula with whole numbers
        - Work with larger numbers
        - Calculate with decimal values
        - Identify and fix common mistakes

        ### 🎯 Features:
        - **Adaptive Difficulty:** System adjusts based on your performance
        - **Immediate Feedback:** Get instant results and explanations
        - **Ontology-Powered Hints:** Context-aware help based on your errors
        - **Progress Tracking:** Monitor your improvement over time
        - **Three Difficulty Levels:** Beginner → Intermediate → Advanced
        """
    )
    
    if not is_logged_in():
        st.info("👉 Create an account or log in to start learning!")
        col1, col2 = st.columns(2)
        with col1:
            if st.button("📝 Register", use_container_width=True):
                st.session_state["page"] = "Register"
                st.rerun()
        with col2:
            if st.button("🔑 Login", use_container_width=True):
                st.session_state["page"] = "Login"
                st.rerun()
    else:
        st.success(f"👋 Welcome back, {st.session_state['user_name']}!")
        if st.button("🚀 Start Practicing", use_container_width=True):
            st.session_state["page"] = "Practice"
            st.rerun()


def page_register():
    st.title("📝 Create Your Account")

    with st.form("register_form"):
        full_name = st.text_input("Full Name", placeholder="John Doe")
        email = st.text_input("Email", placeholder="john@example.com")
        password = st.text_input("Password", type="password", placeholder="Enter password")
        confirm = st.text_input("Confirm Password", type="password", placeholder="Confirm password")
        submitted = st.form_submit_button("✅ Create Account")

    if submitted:
        if not full_name or not email or not password or not confirm:
            st.error("❌ Please fill in all fields.")
            return
        if password != confirm:
            st.error("❌ Passwords do not match.")
            return
        if len(password) < 6:
            st.error("❌ Password must be at least 6 characters.")
            return
        if get_user_by_email(email):
            st.error("❌ Email already registered.")
            return

        create_user(full_name, email, password)
        st.success("✅ Registration successful! You can now log in.")
        time.sleep(1)
        st.session_state["page"] = "Login"
        st.rerun()


def page_login():
    st.title("🔑 Login")

    with st.form("login_form"):
        email = st.text_input("Email", placeholder="your@email.com")
        password = st.text_input("Password", type="password", placeholder="Your password")
        submitted = st.form_submit_button("🚀 Log In")

    if submitted:
        user = get_user_by_email(email)
        if user and user["password_hash"] == hash_password(password):
            login_user_session(user)
            st.success("✅ Logged in successfully!")
            time.sleep(0.5)
            st.session_state["page"] = "Dashboard"
            st.rerun()
        else:
            st.error("❌ Invalid email or password.")


def page_dashboard():
    st.title("📊 Your Learning Dashboard")
    
    user = get_user_by_id(st.session_state["user_id"])

    # Overall stats
    total = user["total_questions"]
    correct = user["correct_questions"]
    accuracy = (correct / total * 100) if total > 0 else 0.0
    avg_time = user["avg_response_time"] or 0.0

    st.subheader("📈 Overall Performance")
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("📝 Total Questions", total)
    col2.metric("✅ Correct", correct)
    col3.metric("📊 Accuracy", f"{accuracy:.1f}%")
    col4.metric("⏱️ Avg Time", f"{avg_time:.1f}s")

    st.write("---")

    # Level-specific performance
    st.subheader("🎯 Performance by Difficulty Level")
    
    current_level = user["current_level"]
    st.info(f"**Current Level:** {DIFFICULTY_LEVELS.get(current_level, current_level).upper()}")

    col1, col2, col3 = st.columns(3)
    
    for idx, (level, label) in enumerate(DIFFICULTY_LEVELS.items()):
        attempted = user[f"{level}_attempted"]
        correct_level = user[f"{level}_correct"]
        accuracy_level = (correct_level / attempted * 100) if attempted > 0 else 0.0
        
        with [col1, col2, col3][idx]:
            is_current = (level == current_level)
            border_color = "blue" if is_current else "gray"
            
            st.markdown(f"**{label}**")
            st.metric("Attempted", attempted)
            st.metric("Correct", correct_level)
            if attempted > 0:
                st.metric("Accuracy", f"{accuracy_level:.1f}%")
            else:
                st.caption("No attempts yet")

    st.write("---")

    # Recent attempts
    st.subheader("📜 Recent Attempts")
    attempts = get_recent_attempts(user["id"], limit=10)
    
    if not attempts:
        st.info("📭 No attempts yet. Go to Practice to start learning!")
    else:
        rows = []
        for a in attempts:
            rows.append({
                "Difficulty": DIFFICULTY_LEVELS.get(a["difficulty"], a["difficulty"]),
                "Base": f"{a['base_value']:.1f}",
                "Height": f"{a['height_value']:.1f}",
                "Your Answer": a["student_answer"],
                "Correct?": "✅" if a["is_correct"] else "❌",
                "Time (s)": f"{(a['response_time'] or 0.0):.1f}",
            })
        st.table(rows)

    st.write("---")

    # Quick actions
    col1, col2 = st.columns(2)
    with col1:
        if st.button("🚀 Practice Now", use_container_width=True):
            st.session_state["page"] = "Practice"
            st.rerun()
    with col2:
        if st.button("👤 View Profile", use_container_width=True):
            st.session_state["page"] = "Profile"
            st.rerun()


def page_profile():
    st.title("👤 Your Profile")
    
    user = get_user_by_id(st.session_state["user_id"])
    created_at = datetime.fromisoformat(user["created_at"])
    
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    
    days_on_platform = (datetime.now(timezone.utc) - created_at).days

    # Profile info
    st.subheader("📋 Profile Information")
    col1, col2 = st.columns(2)
    with col1:
        st.write(f"**Name:** {user['full_name']}")
        st.write(f"**Email:** {user['email']}")
    with col2:
        st.write(f"**Member since:** {created_at.strftime('%Y-%m-%d')}")
        st.write(f"**Days active:** {days_on_platform} 🔥")

    st.write("---")

    # Edit profile
    st.subheader("✏️ Edit Profile")
    
    with st.form("edit_profile_form"):
        new_full_name = st.text_input("Full Name", value=user['full_name'])
        new_password = st.text_input("New Password (leave blank to keep current)", type="password")
        confirm_password = st.text_input("Confirm New Password", type="password")
        submitted = st.form_submit_button("💾 Save Changes")

    if submitted:
        errors = []
        
        if not new_full_name.strip():
            errors.append("Full name cannot be empty.")
        
        if new_password or confirm_password:
            if new_password != confirm_password:
                errors.append("Passwords do not match.")
            elif len(new_password) < 6:
                errors.append("Password must be at least 6 characters.")
        
        if errors:
            for error in errors:
                st.error(f"❌ {error}")
        else:
            conn = get_connection()
            cur = conn.cursor()
            
            if new_password:
                cur.execute(
                    "UPDATE users SET full_name = ?, password_hash = ? WHERE id = ?",
                    (new_full_name, hash_password(new_password), user["id"]),
                )
            else:
                cur.execute(
                    "UPDATE users SET full_name = ? WHERE id = ?",
                    (new_full_name, user["id"]),
                )
            
            conn.commit()
            st.session_state["user_name"] = new_full_name
            
            st.success("✅ Profile updated successfully!")
            st.balloons()
            time.sleep(1)
            st.rerun()


def page_practice():
    st.title("📚 Practice Geometric Shape Area Calculations")

    user = get_user_by_id(st.session_state["user_id"])
    current_level = user["current_level"]

    # Show current level
    st.info(f"**Current Level:** {DIFFICULTY_LEVELS.get(current_level, current_level)}")

    # Progress indicator
    col1, col2, col3 = st.columns(3)
    for idx, (level, label) in enumerate(DIFFICULTY_LEVELS.items()):
        attempted = user[f"{level}_attempted"]
        correct_level = user[f"{level}_correct"]
        
        with [col1, col2, col3][idx]:
            if level == current_level:
                st.success(f"**{label}** ← You are here")
            else:
                st.caption(label)
            
            if attempted > 0:
                accuracy = (correct_level / attempted * 100)
                st.caption(f"{correct_level}/{attempted} correct ({accuracy:.0f}%)")

    st.write("---")

    # Show step-by-step guide
    with st.expander("📖 How to Calculate Triangle Area", expanded=False):
        for step in STEP_BY_STEP_SOLUTIONS[current_level]:
            st.write(step)
        st.info("💡 **Formula:** Area = (base × height) ÷ 2")

    st.write("---")

    # Generate or retrieve question
    if "current_question" not in st.session_state:
        question_text, difficulty, base, height, area = generate_question(current_level)
    else:
        q = st.session_state["current_question"]
        question_text = q["text"]
        difficulty = q["difficulty"]
        base = q["base"]
        height = q["height"]
        area = q["correct_answer"]

    # Display question
    st.subheader("🎯 Question")
    st.info(question_text)
    
    # Visual representation
    st.caption(f"📐 **Base:** {base} units  |  **Height:** {height} units")

    st.write("---")

    # Answer input
    st.subheader("✍️ Your Answer")
    
    if "answer_input_key" not in st.session_state:
        st.session_state["answer_input_key"] = 0
    
    with st.form("answer_form", clear_on_submit=True):
        answer = st.text_input(
            "Enter the area in square units",
            key=f"answer_input_{st.session_state['answer_input_key']}",
            placeholder="e.g., 25 or 12.5"
        )
        
        col1, col2 = st.columns([3, 1])
        with col1:
            submitted = st.form_submit_button("✅ Submit Answer", use_container_width=True)
        with col2:
            skip = st.form_submit_button("⏭️ Skip", use_container_width=True)

    if skip:
        st.session_state.pop("current_question", None)
        st.session_state.pop("last_result", None)
        st.session_state["answer_input_key"] += 1
        st.rerun()

    if submitted:
        if not answer.strip():
            st.error("❌ Please enter an answer.")
        else:
            (
                is_correct,
                error_type,
                hint,
                q_text,
                correct_answer,
                response_time,
                difficulty,
                base_val,
                height_val,
            ) = evaluate_answer(answer)

            # Log attempt
            log_attempt(
                user_id=user["id"],
                difficulty=difficulty,
                question_text=q_text,
                base_value=base_val,
                height_value=height_val,
                correct_answer=correct_answer,
                student_answer=answer,
                is_correct=is_correct,
                error_type=error_type,
                response_time=response_time,
            )
            
            # Update user stats
            update_user_stats(user["id"], difficulty, is_correct, response_time)

            # Store result
            feedback_msg = "✅ Correct! Excellent work!" if is_correct else "❌ Incorrect. Let's learn from this!"
            st.session_state["last_result"] = {
                "feedback": feedback_msg,
                "is_correct": is_correct,
                "correct_answer": correct_answer,
                "hint": hint,
                "error_type": error_type,
                "response_time": response_time,
                "base": base_val,
                "height": height_val,
            }
            st.rerun()

    # Feedback section
    if "last_result" in st.session_state:
        res = st.session_state["last_result"]
        st.write("---")
        st.subheader("📊 Feedback")
        
        # Main feedback
        if res["is_correct"]:
            st.success("🎉 " + res["feedback"])
            st.balloons()
        else:
            st.error(res["feedback"])
        
        # Metrics
        col1, col2, col3 = st.columns(3)
        with col1:
            st.metric("⏱️ Response Time", f"{res['response_time']:.1f}s")
        with col2:
            st.metric("📊 Result", "✅ Correct" if res["is_correct"] else "❌ Incorrect")
        with col3:
            st.metric("🎯 Difficulty", DIFFICULTY_LEVELS.get(difficulty, difficulty))

        # Show correct answer and explanation
        if not res["is_correct"]:
            st.write("---")
            st.subheader("📝 Solution")
            st.warning(f"**Correct Answer:** {res['correct_answer']:.2f} square units")
            
            # Step-by-step solution
            with st.expander("👀 See Step-by-Step Solution", expanded=True):
                st.write(f"**Given:**")
                st.write(f"- Base = {res['base']} units")
                st.write(f"- Height = {res['height']} units")
                st.write("")
                st.write(f"**Solution:**")
                st.write(f"1. Formula: Area = (base × height) ÷ 2")
                st.write(f"2. Substitute: Area = ({res['base']} × {res['height']}) ÷ 2")
                product = res['base'] * res['height']
                st.write(f"3. Multiply: Area = {product} ÷ 2")
                st.write(f"4. Divide: Area = {res['correct_answer']:.2f} square units")
        
        # Show ontology-based hint
        if res["hint"]:
            st.write("---")
            st.info(f"💡 **Hint:** {res['hint']}")
        
        if res["error_type"]:
            st.caption(f"🔍 Error detected: `{res['error_type']}`")

        # Next question button
        st.write("---")
        col1, col2, col3 = st.columns([1, 2, 1])
        with col2:
            if st.button("🚀 Next Question", key="next_btn", use_container_width=True):
                st.session_state.pop("current_question", None)
                st.session_state.pop("last_result", None)
                st.session_state["answer_input_key"] += 1
                st.rerun()


# =========================================================
# MAIN
# =========================================================

def main():
    st.set_page_config(
        page_title="Geometric Shapes Area ITS",
        page_icon="🔺",
        layout="wide",
    )

    # Initialize
    init_db()
    get_reasoner()

    # Sidebar navigation
    with st.sidebar:
        st.title("🔺 Geometric Shapes ITS")
        st.caption("Intelligent Tutoring System")
        
        if is_logged_in():
            st.write("---")
            st.write(f"👋 **{st.session_state['user_name']}**")
            st.caption(f"📧 {st.session_state['user_email']}")
            st.write("---")
            
            page = st.radio(
                "📍 Navigate",
                ["Home", "Dashboard", "Practice", "Profile"],
                index=["Home", "Dashboard", "Practice", "Profile"].index(
                    st.session_state.get("page", "Home")
                ) if st.session_state.get("page") in ["Home", "Dashboard", "Practice", "Profile"] else 0,
            )
            
            st.write("---")
            
            if st.button("🚪 Logout", use_container_width=True):
                logout_user_session()
                st.session_state["page"] = "Home"
                st.rerun()
        else:
            page = st.radio(
                "📍 Navigate",
                ["Home", "Login", "Register"],
                index=["Home", "Login", "Register"].index(
                    st.session_state.get("page", "Home")
                ) if st.session_state.get("page") in ["Home", "Login", "Register"] else 0,
            )
        
        st.write("---")
        st.caption("🦉 Powered by Ontology")
        st.caption("Built with Streamlit")

    st.session_state["page"] = page

    # Route to pages
    if page == "Home":
        page_home()
    elif page == "Login":
        page_login()
    elif page == "Register":
        page_register()
    elif page == "Dashboard":
        if is_logged_in():
            page_dashboard()
        else:
            st.warning("⚠️ Please log in first.")
            page_login()
    elif page == "Practice":
        if is_logged_in():
            page_practice()
        else:
            st.warning("⚠️ Please log in first.")
            page_login()
    elif page == "Profile":
        if is_logged_in():
            page_profile()
        else:
            st.warning("⚠️ Please log in first.")
            page_login()


if __name__ == "__main__":
    main()