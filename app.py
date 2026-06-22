import csv
import io
import os
from datetime import datetime
from functools import wraps
from uuid import uuid4

from dotenv import load_dotenv
from flask import Flask, Response, flash, redirect, render_template, request, send_from_directory, session, url_for
from werkzeug.utils import secure_filename

from models import Assignment, Course, FeedbackLog, Submission, User, db, init_db
from similarity import analysis_mode_label, build_code_static_summary, build_compare_analysis, calculate_similarity
from utils import convert_docx_to_html, detect_file_extension, extract_text_from_file
from llm_feedback import generate_ai_suggestion, llm_client

load_dotenv()

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
UPLOAD_FOLDER = os.path.join(BASE_DIR, 'uploads')
MIN_TEXT_LEN = 200  # 最少文本长度（字符），低于该阈值则不进行文本相似度判定

app = Flask(__name__)
app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'dev-secret-key-change-me')
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///' + os.path.join(BASE_DIR, 'app.db')
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# —— LLM 辅助反馈配置 ——
# 通过 .env 文件或环境变量配置，未配置时 LLM 反馈模块自动回退到规则引擎
app.config['LLM_API_KEY'] = os.environ.get('LLM_API_KEY')
app.config['LLM_BASE_URL'] = os.environ.get('LLM_BASE_URL', 'https://api.deepseek.com/v1')
app.config['LLM_MODEL'] = os.environ.get('LLM_MODEL', 'deepseek-chat')
app.config['LLM_TIMEOUT'] = int(os.environ.get('LLM_TIMEOUT', '30'))

os.makedirs(UPLOAD_FOLDER, exist_ok=True)
db.init_app(app)
init_db(app)
llm_client.init_app(app)


AUTH_STORE = {}


def get_tab_id():
    tab_id = request.values.get('tab_id')
    if tab_id:
        return tab_id
    return request.args.get('tab_id')


def redirect_with_tab(endpoint, **values):
    tab_id = get_tab_id()
    if tab_id and 'tab_id' not in values:
        values['tab_id'] = tab_id
    return redirect(url_for(endpoint, **values))


@app.context_processor
def inject_auth_context():
    current_user = get_current_user()
    # Provide both raw role and a localized label for templates
    role = current_user.role if current_user else None
    role_label = None
    if role == 'student':
        role_label = '学生'
    elif role == 'teacher':
        role_label = '教师'
    return {
        'current_user_name': current_user.username if current_user else None,
        'current_user_role': role,
        'current_user_role_label': role_label,
        'current_tab_id': get_tab_id(),
    }


def get_current_user():
    tab_id = get_tab_id()
    if not tab_id:
        return None
    auth_state = AUTH_STORE.get(tab_id)
    if not auth_state:
        return None
    return db.session.get(User, auth_state['user_id'])


def login_required(role=None):
    def decorator(view_function):
        @wraps(view_function)
        def wrapper(*args, **kwargs):
            current_user = get_current_user()
            if current_user is None:
                flash('请先登录。', 'warning')
                return redirect_with_tab('login')
            if role and current_user.role != role:
                flash('无权限访问该页面。', 'danger')
                return redirect_with_tab('dashboard')
            return view_function(*args, **kwargs)

        return wrapper

    return decorator


def format_datetime(value):
    if not value:
        return ''
    if isinstance(value, datetime):
        return value.strftime('%Y-%m-%d %H:%M')
    return str(value)


def course_to_dict(course):
    return {
        'id': course.id,
        'name': course.name,
        'teacher': course.teacher.username if course.teacher else '',
    }


def assignment_to_dict(assignment, status=None):
    payload = {
        'id': assignment.id,
        'title': assignment.title,
        'deadline': format_datetime(assignment.deadline),
    }
    if status is not None:
        payload['status'] = status
    return payload


def submission_to_dict(submission):
    similar_to_submission = submission.similar_to_submission
    mode_label = analysis_mode_label(submission.file_path)
    file_name = os.path.basename(submission.file_path) if submission.file_path else ''
    file_ext = detect_file_extension(submission.file_path or '', file_name)
    return {
        'id': submission.id,
        'assignment': submission.assignment.title if submission.assignment else '',
        'student': submission.student.username if submission.student else '',
        'submit_time': format_datetime(submission.submit_time),
        'score': submission.score,
        'feedback': submission.feedback or '',
        'similarity': float(submission.similarity_score or 0),
        'similarity_score': float(submission.similarity_score or 0),
        'content_text': submission.content_text or '',
        'file_path': submission.file_path,
        'file_name': file_name,
        'file_ext': file_ext,
        'analysis_mode_label': mode_label,
        'similar_to_submission_id': submission.similar_to_submission_id,
        'similar_to_student': similar_to_submission.student.username if similar_to_submission and similar_to_submission.student else '',
        'similar_to_submit_time': format_datetime(similar_to_submission.submit_time) if similar_to_submission else '',
        'similar_to_assignment': similar_to_submission.assignment.title if similar_to_submission and similar_to_submission.assignment else '',
        'is_late': bool(submission.is_late),
    }


def get_submission_origin_info(submission):
    similar_to_submission = submission.similar_to_submission
    if not similar_to_submission:
        return {
            'student': '',
            'submit_time': '',
            'assignment': '',
        }

    return {
        'student': similar_to_submission.student.username if similar_to_submission.student else '',
        'submit_time': format_datetime(similar_to_submission.submit_time),
        'assignment': similar_to_submission.assignment.title if similar_to_submission.assignment else '',
    }


def build_feedback_suggestion(submission):
    mode_label = analysis_mode_label(submission.file_path)
    similarity = float(submission.similarity_score or 0)
    score = submission.score
    origin_info = get_submission_origin_info(submission)
    static_summary = build_code_static_summary(submission.content_text or '', submission.file_path)

    # —— 尝试调用 LLM 生成 AI 辅助建议 ——
    ai_suggestion = None
    if llm_client.enabled:
        try:
            submission_dict = submission_to_dict(submission)
            suggestion_context = {
                'mode_label': mode_label,
                'static_points': static_summary.get('points', []),
            }
            ai_suggestion = generate_ai_suggestion(submission_dict, suggestion_context)
        except Exception:
            ai_suggestion = None

    if ai_suggestion:
        # 使用 AI 建议
        headline = ai_suggestion['headline']
        summary = ai_suggestion['summary']
        points = ai_suggestion['points']
        source = 'ai'
        # 补充确保关键信息不丢失
        if similarity is not None:
            has_similarity = any(
                f'{similarity:.1f}' in p or f'{similarity:.2f}' in p
                for p in points
            )
            if not has_similarity:
                points.insert(0, f'相似度：{similarity:.2f}%')
        if submission.similar_to_submission_id and origin_info.get('student'):
            has_origin = any(origin_info['student'] in p for p in points)
            if not has_origin:
                points.append(f"最相似源头：{origin_info['student']}")
    else:
        # 回退到规则引擎
        source = 'rule'
        if mode_label == '代码静态检查':
            headline = '代码静态检查建议'
            summary = static_summary['summary']
            points = static_summary['points'][:]
            if submission.similar_to_submission_id:
                points.append(f"最相似源头：{origin_info['student'] or '未知提交'}")
            if similarity >= 80:
                points.append('与历史代码高度接近，建议先核查是否存在整体复用。')
            elif similarity >= 50:
                points.append('与历史代码存在明显相似痕迹，建议重点检查结构和关键函数。')
            else:
                points.append('与历史代码差异较大，可按常规静态检查继续处理。')
        else:
            if similarity >= 85:
                headline = '文本相似度提醒'
                summary = '该提交与历史作业非常接近，建议先核对内容来源，再决定是否扣分或要求说明。'
            elif similarity >= 60:
                headline = '文本相似度提醒'
                summary = '该提交存在明显复用痕迹，建议结合结构、表述和过程性证据进行确认。'
            elif similarity >= 30:
                headline = '文本相似度提醒'
                summary = '该提交存在一定相似度，建议快速浏览关键段落，确认是否属于正常知识重述。'
            else:
                headline = '文本相似度提醒'
                summary = '当前提交与历史作业差异较大，可按常规标准继续批改。'

            points = [f'相似度：{similarity:.2f}%']
            if submission.similar_to_submission_id:
                points.append(f"最相似源头：{origin_info['student'] or '未知提交'}")
            if score is not None and score < 60:
                points.append('得分偏低，建议在反馈中明确指出薄弱点。')
            elif score is not None and score >= 85:
                points.append('完成度较高，可在反馈中补充亮点与改进建议。')

    return {
        'headline': headline,
        'summary': summary,
        'points': points,
        'mode_label': mode_label,
        'similarity': similarity,
        'source': source,
    }


def recalculate_assignment_similarities(assignment_id):
    """重新计算某作业下所有提交的两两相似度。

    每有新提交时调用，对该作业所有提交做两两对比，为每份提交找出
    与之最相似的另一份提交，更新 similarity_score 和 similar_to_submission_id。
    仅有 0 或 1 份提交时，相似度定为 0。
    """
    submissions = (
        Submission.query
        .filter_by(assignment_id=assignment_id)
        .order_by(Submission.submit_time.asc())
        .all()
    )

    if not submissions:
        return

    # 筛选文本充足的提交（低于 MIN_TEXT_LEN 的不参与对比）
    valid = []
    for s in submissions:
        text = s.content_text or ''
        if len(text) >= MIN_TEXT_LEN:
            valid.append(s)

    # 重置所有提交的相似度
    for s in submissions:
        text = s.content_text or ''
        if text and len(text) >= MIN_TEXT_LEN:
            s.similarity_score = 0.0
            s.similar_to_submission_id = None
        else:
            s.similarity_score = None
            s.similar_to_submission_id = None

    if len(valid) < 2:
        return

    # 两两对比，为每份提交找到最相似的源头
    for i, sub_a in enumerate(valid):
        best_score = 0.0
        best_id = None
        text_a = sub_a.content_text or ''
        filename_a = os.path.basename(sub_a.file_path or '')

        for j, sub_b in enumerate(valid):
            if i == j:
                continue
            text_b = sub_b.content_text or ''
            score, _ = calculate_similarity(text_a, [text_b], filename_a)
            if score > best_score:
                best_score = score
                best_id = sub_b.id

        sub_a.similarity_score = round(best_score, 2)
        sub_a.similar_to_submission_id = best_id


def feedback_log_to_dict(log):
    submission = log.submission
    return {
        'created_at': format_datetime(log.created_at),
        'teacher': log.teacher.username if log.teacher else '',
        'student': submission.student.username if submission and submission.student else '',
        'assignment': log.assignment.title if log.assignment else '',
        'score': log.score,
        'feedback': log.feedback or '',
        'suggestion_title': log.suggestion_title,
        'suggestion_text': log.suggestion_text,
        'analysis_mode_label': analysis_mode_label(submission.file_path) if submission else '文本相似度',
        'submission_id': submission.id if submission else None,
    }


def log_feedback_action(submission, teacher, score, feedback, suggestion):
    suggestion_text = suggestion['summary']
    if suggestion.get('points'):
        suggestion_text = suggestion_text + '\n' + '\n'.join(f'- {point}' for point in suggestion['points'])
    log_entry = FeedbackLog(
        submission_id=submission.id,
        teacher_id=teacher.id,
        assignment_id=submission.assignment_id,
        score=score,
        feedback=feedback,
        suggestion_title=suggestion['headline'],
        suggestion_text=suggestion_text,
    )
    db.session.add(log_entry)
    return log_entry


def build_score_distribution(scores):
    labels = ['0-59', '60-69', '70-79', '80-89', '90-100']
    counts = [0, 0, 0, 0, 0]
    for score in scores:
        if score < 60:
            counts[0] += 1
        elif score < 70:
            counts[1] += 1
        elif score < 80:
            counts[2] += 1
        elif score < 90:
            counts[3] += 1
        else:
            counts[4] += 1
    return labels, counts


def build_similarity_distribution(similarities):
    labels = ['0-30%', '30-60%', '60-80%', '80-100%']
    counts = [0, 0, 0, 0]
    for similarity in similarities:
        if similarity < 30:
            counts[0] += 1
        elif similarity < 60:
            counts[1] += 1
        elif similarity < 80:
            counts[2] += 1
        else:
            counts[3] += 1
    return labels, counts


def build_grade_statistics_context(current_user, assignment_id, selected_course_id=None):
    teacher_courses = Course.query.filter_by(teacher_id=current_user.id).order_by(Course.id.asc()).all()
    selected_course = None
    selected_assignment = None

    if selected_course_id is not None:
        selected_course = next((course for course in teacher_courses if course.id == selected_course_id), None)

    requested_assignment = None
    if assignment_id is not None:
        requested_assignment = db.session.get(Assignment, assignment_id)
        if requested_assignment is not None and requested_assignment.course.teacher_id != current_user.id:
            requested_assignment = None

    if selected_course is None and requested_assignment is not None:
        selected_course = requested_assignment.course

    if selected_course is None and teacher_courses:
        selected_course = teacher_courses[0]

    assignments = []
    if selected_course is not None:
        assignments = (
            Assignment.query.filter_by(course_id=selected_course.id)
            .order_by(Assignment.deadline.asc(), Assignment.id.asc())
            .all()
        )

    if requested_assignment is not None and selected_course is not None and requested_assignment.course_id == selected_course.id:
        selected_assignment = requested_assignment

    if selected_assignment is None and assignments:
        selected_assignment = assignments[0]

    submissions = []
    if selected_assignment is not None:
        submissions = Submission.query.filter_by(assignment_id=selected_assignment.id).order_by(Submission.submit_time.asc()).all()

    scores = [float(submission.score) for submission in submissions if submission.score is not None]
    # Only include similarity values that were actually computed (avoid counting None as 0)
    similarities = [float(submission.similarity_score) for submission in submissions if submission.similarity_score is not None]
    score_labels, score_values = build_score_distribution(scores)
    similarity_labels, similarity_values = build_similarity_distribution(similarities)

    statistics = {
        'assignment_title': selected_assignment.title if selected_assignment else '',
        'submission_count': len(submissions),
        'average_score': round(sum(scores) / len(scores), 2) if scores else 0.0,
        'max_score': round(max(scores), 2) if scores else 0.0,
        'min_score': round(min(scores), 2) if scores else 0.0,
        'score_labels': score_labels,
        'score_values': score_values,
        'similarity_labels': similarity_labels,
        'similarity_values': similarity_values,
    }

    course_options = [
        {
            'id': course.id,
            'name': course.name,
            'selected': selected_course is not None and course.id == selected_course.id,
        }
        for course in teacher_courses
    ]
    assignment_options = [
        {
            'id': assignment.id,
            'title': assignment.title,
            'selected': selected_assignment is not None and assignment.id == selected_assignment.id,
        }
        for assignment in assignments
    ]

    page_assignment_id = selected_assignment.id if selected_assignment is not None else assignment_id
    return {
        'statistics': statistics,
        'course_options': course_options,
        'assignment_options': assignment_options,
        'selected_course_id': selected_course.id if selected_course else None,
        'selected_course_name': selected_course.name if selected_course else '',
        'selected_assignment_id': selected_assignment.id if selected_assignment else None,
        'selected_assignment_title': selected_assignment.title if selected_assignment else '',
        'page_assignment_id': page_assignment_id,
        'has_courses': bool(teacher_courses),
        'has_assignments': bool(assignments),
        'submission_rows': [submission_to_dict(submission) for submission in submissions],
    }


@app.route('/')
def index():
    return redirect_with_tab('login')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if get_current_user() is not None:
        return redirect_with_tab('dashboard')

    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        selected_role = request.form.get('role', '').strip()
        tab_id = get_tab_id() or uuid4().hex

        user = User.query.filter_by(username=username).first()
        if user is None or user.password != password:
            flash('用户名或密码错误。', 'danger')
            return render_template('login.html')
        if selected_role and selected_role != user.role:
            flash('登录角色与账号角色不一致。', 'danger')
            return render_template('login.html')

        AUTH_STORE[tab_id] = {
            'user_id': user.id,
            'username': user.username,
            'role': user.role,
        }
        flash('登录成功。', 'success')
        return redirect(url_for('dashboard', tab_id=tab_id))

    return render_template('login.html')


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        password = request.form.get('password', '').strip()
        confirm_password = request.form.get('confirm_password', '').strip()
        role = request.form.get('role', 'student').strip()

        if not username or not password:
            flash('用户名和密码不能为空。', 'danger')
            return render_template('register.html')
        if password != confirm_password:
            flash('两次输入的密码不一致。', 'danger')
            return render_template('register.html')
        if role not in {'teacher', 'student'}:
            flash('角色选择无效。', 'danger')
            return render_template('register.html')
        if User.query.filter_by(username=username).first() is not None:
            flash('用户名已存在，请更换用户名。', 'danger')
            return render_template('register.html')

        new_user = User(username=username, password=password, role=role)
        db.session.add(new_user)
        db.session.commit()
        flash('注册成功，请登录。', 'success')
        return redirect_with_tab('login')

    return render_template('register.html')


@app.route('/logout')
def logout():
    tab_id = get_tab_id()
    if tab_id:
        AUTH_STORE.pop(tab_id, None)
    session.clear()
    flash('已退出登录。', 'info')
    return redirect_with_tab('login')


@app.route('/dashboard')
@login_required()
def dashboard():
    current_user = get_current_user()

    if current_user.role == 'teacher':
        courses = Course.query.filter_by(teacher_id=current_user.id).all()
        course_ids = [course.id for course in courses]
        assignments = Assignment.query.filter(Assignment.course_id.in_(course_ids)).all() if course_ids else []
        assignment_ids = [assignment.id for assignment in assignments]
        submissions = (
            Submission.query.filter(Submission.assignment_id.in_(assignment_ids)).order_by(Submission.submit_time.desc()).all()
            if assignment_ids
            else []
        )
        stats = {
            'courses': len(courses),
            'assignments': len(assignments),
            'submissions': len(submissions),
            'flagged': sum(1 for submission in submissions if (submission.similarity_score or 0) > 70),
        }
        recent_submissions = [submission_to_dict(submission) for submission in submissions[:5]]
        featured_assignment_id = assignments[0].id if assignments else None
        featured_course_id = None
        quick_actions = [
            {'label': '课程管理', 'url': url_for('teacher_courses'), 'class': 'btn-primary'},
            {'label': '新建课程', 'url': url_for('create_course'), 'class': 'btn-success'},
            {'label': '新建作业', 'url': url_for('create_assignment'), 'class': 'btn-warning'},
        ]
    else:
        enrolled_courses = list(current_user.enrolled_courses)
        course_ids = [course.id for course in enrolled_courses]
        assignments = Assignment.query.filter(Assignment.course_id.in_(course_ids)).all() if course_ids else []
        submissions = Submission.query.filter_by(student_id=current_user.id).order_by(Submission.submit_time.desc()).all()
        stats = {
            'courses': len(enrolled_courses),
            'assignments': len(assignments),
            'submissions': len(submissions),
            'flagged': sum(1 for submission in submissions if (submission.similarity_score or 0) > 70),
        }
        recent_submissions = [submission_to_dict(submission) for submission in submissions[:5]]
        featured_assignment_id = None
        featured_course_id = enrolled_courses[0].id if enrolled_courses else None
        quick_actions = [
            {'label': '立即选课', 'url': url_for('student_select_course'), 'class': 'btn-primary'},
            {'label': '我的课程', 'url': url_for('student_my_courses'), 'class': 'btn-success'},
            {'label': '我的提交', 'url': url_for('my_submissions'), 'class': 'btn-warning'},
        ]

    return render_template(
        'dashboard.html',
        role=current_user.role,
        stats=stats,
        recent_submissions=recent_submissions,
        quick_actions=quick_actions,
        featured_assignment_id=featured_assignment_id,
        featured_course_id=featured_course_id,
    )


@app.route('/teacher/courses')
@login_required('teacher')
def teacher_courses():
    current_user = get_current_user()
    courses = [course_to_dict(course) for course in Course.query.filter_by(teacher_id=current_user.id).order_by(Course.id.desc()).all()]
    return render_template('teacher/courses.html', courses=courses)


@app.route('/teacher/course/<int:id>/delete', methods=['POST'])
@login_required('teacher')
def delete_course(id):
    current_user = get_current_user()
    course = db.session.get(Course, id)
    if course is None or course.teacher_id != current_user.id:
        flash('课程不存在或无权限删除。', 'danger')
        return redirect_with_tab('teacher_courses')

    # 级联删除：该课程下所有作业的提交 → 作业 → 课程
    assignments = Assignment.query.filter_by(course_id=id).all()
    for assignment in assignments:
        Submission.query.filter_by(assignment_id=assignment.id).delete()
        FeedbackLog.query.filter_by(assignment_id=assignment.id).delete()
        db.session.delete(assignment)
    db.session.delete(course)
    db.session.commit()
    flash('课程已删除。', 'success')
    return redirect_with_tab('teacher_courses')


@app.route('/teacher/create_course', methods=['GET', 'POST'])
@login_required('teacher')
def create_course():
    current_user = get_current_user()

    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        if not name:
            flash('课程名称不能为空。', 'danger')
        else:
            new_course = Course(name=name, teacher_id=current_user.id)
            db.session.add(new_course)
            db.session.commit()
            flash('课程创建成功。', 'success')
            return redirect_with_tab('teacher_courses')

    teachers = User.query.filter_by(role='teacher').order_by(User.id.asc()).all()
    teacher_options = [{'id': teacher.id, 'username': teacher.username} for teacher in teachers]
    return render_template('teacher/create_course.html', teachers=teacher_options)


@app.route('/teacher/course/<int:id>/assignments')
@login_required('teacher')
def teacher_course_assignments(id):
    current_user = get_current_user()
    course = db.session.get(Course, id)
    if course is None or course.teacher_id != current_user.id:
        flash('课程不存在或无权限查看。', 'danger')
        return redirect_with_tab('teacher_courses')

    assignments = [assignment_to_dict(assignment) for assignment in Assignment.query.filter_by(course_id=id).order_by(Assignment.deadline.asc()).all()]
    return render_template('teacher/assignments.html', course_id=id, assignments=assignments)


@app.route('/teacher/assignment/<int:id>/delete', methods=['POST'])
@login_required('teacher')
def delete_assignment(id):
    current_user = get_current_user()
    assignment = db.session.get(Assignment, id)
    if assignment is None or assignment.course.teacher_id != current_user.id:
        flash('作业不存在或无权限删除。', 'danger')
        return redirect_with_tab('teacher_courses')

    course_id = assignment.course_id
    Submission.query.filter_by(assignment_id=id).delete()
    FeedbackLog.query.filter_by(assignment_id=id).delete()
    db.session.delete(assignment)
    db.session.commit()
    flash('作业已删除。', 'success')
    return redirect_with_tab('teacher_course_assignments', id=course_id)


@app.route('/teacher/assignment/<int:id>/unsubmitted')
@login_required('teacher')
def assignment_unsubmitted(id):
    current_user = get_current_user()
    assignment = db.session.get(Assignment, id)
    if assignment is None or assignment.course.teacher_id != current_user.id:
        flash('作业不存在或无权限查看。', 'danger')
        return redirect_with_tab('teacher_courses')

    course = assignment.course
    # 选了该课程的所有学生
    enrolled_students = course.students
    # 已提交的学生 ID 集合
    submitted_ids = {
        s.student_id
        for s in Submission.query.filter_by(assignment_id=id).all()
    }
    # 未在截止前提交的学生
    unsubmitted = [s for s in enrolled_students if s.id not in submitted_ids]

    student_list = [{'id': s.id, 'username': s.username} for s in unsubmitted]
    return render_template(
        'teacher/unsubmitted.html',
        assignment=assignment_to_dict(assignment),
        students=student_list,
    )


@app.route('/teacher/create_assignment', methods=['GET', 'POST'])
@login_required('teacher')
def create_assignment():
    current_user = get_current_user()
    teacher_courses_query = Course.query.filter_by(teacher_id=current_user.id).order_by(Course.id.asc())
    courses = [{'id': course.id, 'name': course.name} for course in teacher_courses_query.all()]

    if request.method == 'POST':
        course_id = request.form.get('course_id', type=int)
        title = request.form.get('title', '').strip()
        deadline_value = request.form.get('deadline', '').strip()
        description = request.form.get('description', '').strip()
        course = db.session.get(Course, course_id) if course_id else None

        if course is None or course.teacher_id != current_user.id:
            flash('请选择有效的课程。', 'danger')
        elif not title:
            flash('作业标题不能为空。', 'danger')
        else:
            deadline = datetime.now()
            if deadline_value:
                try:
                    deadline = datetime.fromisoformat(deadline_value)
                except ValueError:
                    flash('截止时间格式无效。', 'danger')
                    return render_template('teacher/create_assignment.html', courses=courses)

            new_assignment = Assignment(
                course_id=course_id,
                title=title,
                deadline=deadline,
                description=description,
            )
            db.session.add(new_assignment)
            db.session.commit()
            flash('作业创建成功。', 'success')
            return redirect_with_tab('teacher_course_assignments', id=course_id)

    return render_template('teacher/create_assignment.html', courses=courses)


@app.route('/student/select_course')
@login_required('student')
def student_select_course():
    current_user = get_current_user()
    enrolled_ids = [course.id for course in current_user.enrolled_courses]
    if enrolled_ids:
        available_courses = Course.query.filter(~Course.id.in_(enrolled_ids)).order_by(Course.id.asc()).all()
    else:
        available_courses = Course.query.order_by(Course.id.asc()).all()

    courses = [
        {
            'id': course.id,
            'name': course.name,
            'teacher': course.teacher.username if course.teacher else '',
            'selected': course.id in enrolled_ids,
        }
        for course in available_courses
    ]
    return render_template('student/select_course.html', courses=courses)


@app.route('/student/select/<int:course_id>', methods=['GET', 'POST'])
@login_required('student')
def student_select(course_id):
    if request.method != 'POST':
        return redirect_with_tab('student_select_course')

    current_user = get_current_user()
    course = db.session.get(Course, course_id)
    if course is None:
        flash('课程不存在。', 'danger')
        return redirect_with_tab('student_select_course')

    if course not in current_user.enrolled_courses:
        current_user.enrolled_courses.append(course)
        db.session.commit()
        flash('选课成功。', 'success')
    else:
        flash('你已经选过该课程。', 'info')

    return redirect_with_tab('student_select_course')


@app.route('/student/my_courses')
@login_required('student')
def student_my_courses():
    current_user = get_current_user()
    my_courses = []
    for course in current_user.enrolled_courses:
        assignment_count = Assignment.query.filter_by(course_id=course.id).count()
        submission_count = (
            Submission.query.join(Assignment, Submission.assignment_id == Assignment.id)
            .filter(Assignment.course_id == course.id, Submission.student_id == current_user.id)
            .count()
        )
        progress = int((submission_count / assignment_count) * 100) if assignment_count else 0
        my_courses.append(
            {
                'id': course.id,
                'name': course.name,
                'teacher': course.teacher.username if course.teacher else '',
                'progress': progress,
            }
        )

    return render_template('student/my_courses.html', courses=my_courses)


@app.route('/student/assignments/<int:course_id>')
@login_required('student')
def student_assignments(course_id):
    current_user = get_current_user()
    course = db.session.get(Course, course_id)
    if course is None or course not in current_user.enrolled_courses:
        flash('你未选修该课程。', 'danger')
        return redirect_with_tab('student_select_course')

    submitted_assignment_ids = {
        submission.assignment_id
        for submission in Submission.query.filter_by(student_id=current_user.id).all()
    }
    # 获取该学生在本课程下的所有提交，用于判断是否补交
    student_submissions = {
        s.assignment_id: s
        for s in Submission.query.filter_by(student_id=current_user.id).join(
            Assignment, Submission.assignment_id == Assignment.id
        ).filter(Assignment.course_id == course_id).all()
    }
    now = datetime.now()
    assignments = []
    for assignment in Assignment.query.filter_by(course_id=course_id).order_by(Assignment.deadline.asc()).all():
        if assignment.id in submitted_assignment_ids:
            sub = student_submissions.get(assignment.id)
            if sub and sub.is_late:
                status = '已补交'
            else:
                status = '已提交'
        else:
            status = '未提交'
        is_past = bool(assignment.deadline and now > assignment.deadline)
        assignment_dict = assignment_to_dict(assignment, status=status)
        assignment_dict['is_past'] = is_past
        assignment_dict['deadline_raw'] = assignment.deadline
        assignments.append(assignment_dict)

    return render_template('student/assignments.html', course_id=course_id, assignments=assignments)


@app.route('/submission/upload/<int:assignment_id>', methods=['GET', 'POST'])
@login_required('student')
def upload_submission(assignment_id):
    current_user = get_current_user()
    assignment = db.session.get(Assignment, assignment_id)
    if assignment is None:
        flash('作业不存在。', 'danger')
        return redirect_with_tab('student_my_courses')

    now = datetime.now()
    is_past_deadline = assignment.deadline and now > assignment.deadline

    if request.method == 'POST':
        uploaded_file = request.files.get('submission_file')
        raw_text = request.form.get('content_text', '').strip()
        extracted_text = ''
        saved_relative_path = ''
        uploaded_filename = uploaded_file.filename if uploaded_file and uploaded_file.filename else ''

        if uploaded_filename:
            safe_name = secure_filename(uploaded_filename)
            unique_name = f'{uuid4().hex}_{safe_name}'
            absolute_path = os.path.join(app.config['UPLOAD_FOLDER'], unique_name)
            uploaded_file.save(absolute_path)
            saved_relative_path = os.path.join('uploads', unique_name)
            extracted_text = extract_text_from_file(absolute_path, uploaded_filename)

        final_text = extracted_text.strip() if extracted_text else raw_text
        if not final_text and not saved_relative_path:
            flash('请至少上传文件或填写文本内容。', 'danger')
            return render_template('submission/upload.html', assignment=assignment_to_dict(assignment), is_past_deadline=is_past_deadline)

        # 如有上传文件但文本过短，提示相似度暂不计算
        if saved_relative_path and (not final_text or len(final_text) < MIN_TEXT_LEN):
            flash('提交含较少可比文本（可能为图片或封面），相似度暂不计算。', 'info')

        # 先保存提交，标记是否补交
        submission = Submission(
            assignment_id=assignment_id,
            student_id=current_user.id,
            file_path=saved_relative_path,
            content_text=final_text,
            submit_time=now,
            similarity_score=0.0,
            similar_to_submission_id=None,
            is_late=is_past_deadline,
        )
        db.session.add(submission)
        db.session.commit()

        # 重新计算该作业下所有提交的两两相似度（补交同样参与）
        recalculate_assignment_similarities(assignment_id)
        db.session.commit()

        if is_past_deadline:
            flash('补交成功（已过截止时间）。', 'warning')
        else:
            flash('提交成功。', 'success')
        return redirect_with_tab('my_submissions')

    return render_template('submission/upload.html', assignment=assignment_to_dict(assignment), is_past_deadline=is_past_deadline)


@app.route('/submission/my_submissions')
@login_required()
def my_submissions():
    current_user = get_current_user()
    if current_user.role == 'teacher':
        query = Submission.query.order_by(Submission.submit_time.desc())
    else:
        query = Submission.query.filter_by(student_id=current_user.id).order_by(Submission.submit_time.desc())

    submissions = [submission_to_dict(submission) for submission in query.all()]
    return render_template('submission/my_submissions.html', submissions=submissions)


@app.route('/submission/view/<int:id>')
@login_required()
def view_submission(id):
    current_user = get_current_user()
    submission = db.session.get(Submission, id)
    if submission is None:
        flash('提交记录不存在。', 'danger')
        return redirect_with_tab('my_submissions')

    if current_user.role != 'teacher' and submission.student_id != current_user.id:
        flash('无权限查看该提交。', 'danger')
        return redirect_with_tab('my_submissions')

    payload = submission_to_dict(submission)
    payload['warning'] = (submission.similarity_score or 0) > 70
    return render_template('submission/view_submission.html', submission=payload)


@app.route('/submission/preview/<int:id>')
@login_required()
def submission_preview(id):
    current_user = get_current_user()
    submission = db.session.get(Submission, id)
    if submission is None:
        flash('提交记录不存在。', 'danger')
        return redirect_with_tab('my_submissions')

    if current_user.role != 'teacher' and submission.student_id != current_user.id:
        flash('无权限查看该提交。', 'danger')
        return redirect_with_tab('my_submissions')

    file_ext = detect_file_extension(submission.file_path or '', os.path.basename(submission.file_path or ''))
    if file_ext != '.docx':
        flash('当前在线预览仅支持 Word 文档（.docx）。', 'warning')
        return redirect_with_tab('view_submission', id=id)

    file_abs_path = os.path.join(BASE_DIR, submission.file_path.replace('\\', '/'))
    preview_html = convert_docx_to_html(file_abs_path)

    from_page = request.args.get('from_page', '').strip().lower()
    tab_id = get_tab_id()
    if from_page == 'grade':
        back_label = '返回批改详情'
        back_url = url_for('grade_detail', submission_id=submission.id, tab_id=tab_id) if tab_id else url_for('grade_detail', submission_id=submission.id)
    else:
        back_label = '返回提交详情'
        back_url = url_for('view_submission', id=submission.id, tab_id=tab_id) if tab_id else url_for('view_submission', id=submission.id)

    return render_template(
        'submission/docx_preview.html',
        submission=submission_to_dict(submission),
        preview_html=preview_html,
        back_label=back_label,
        back_url=back_url,
    )


@app.route('/submission/file/<int:id>')
@login_required()
def submission_file(id):
    current_user = get_current_user()
    submission = db.session.get(Submission, id)
    if submission is None:
        flash('提交记录不存在。', 'danger')
        return redirect_with_tab('my_submissions')

    if current_user.role != 'teacher' and submission.student_id != current_user.id:
        flash('无权限查看该提交。', 'danger')
        return redirect_with_tab('my_submissions')

    if not submission.file_path:
        flash('该提交没有上传原文件。', 'warning')
        return redirect_with_tab('view_submission', id=id)

    relative_path = submission.file_path.replace('\\', '/').lstrip('/')
    directory = os.path.join(BASE_DIR)
    filename = relative_path
    if relative_path.startswith('uploads/'):
        directory = os.path.join(BASE_DIR, 'uploads')
        filename = relative_path.split('/', 1)[1]

    download = request.args.get('download') == '1'
    return send_from_directory(directory, filename, as_attachment=download)


@app.route('/grade/list/<int:assignment_id>')
@login_required('teacher')
def grade_list(assignment_id):
    assignment = db.session.get(Assignment, assignment_id)
    if assignment is None:
        flash('作业不存在。', 'danger')
        return redirect_with_tab('teacher_courses')

    submissions = [submission_to_dict(submission) for submission in Submission.query.filter_by(assignment_id=assignment_id).order_by(Submission.submit_time.asc()).all()]
    return render_template('grade/grade_list.html', assignment_id=assignment_id, submissions=submissions)


@app.route('/grade/detail/<int:submission_id>', methods=['GET', 'POST'])
@login_required('teacher')
def grade_detail(submission_id):
    current_user = get_current_user()
    submission = db.session.get(Submission, submission_id)
    if submission is None:
        flash('提交记录不存在。', 'danger')
        return redirect_with_tab('teacher_courses')

    # — 从缓存读取 AI 建议，避免重复消耗 API Key —
    force_refresh = request.args.get('refresh') == '1'
    suggestion = None
    if not force_refresh and submission.ai_feedback_cache:
        try:
            import json
            suggestion = json.loads(submission.ai_feedback_cache)
        except Exception:
            suggestion = None

    if suggestion is None:
        suggestion = build_feedback_suggestion(submission)
        # 仅缓存 AI 生成的结果（规则引擎结果不需要缓存，速度很快）
        if suggestion.get('source') == 'ai':
            try:
                import json
                submission.ai_feedback_cache = json.dumps(suggestion, ensure_ascii=False)
                db.session.commit()
            except Exception:
                pass

    existing_logs = (
        FeedbackLog.query.filter_by(submission_id=submission.id)
        .order_by(FeedbackLog.created_at.desc())
        .all()
    )

    if request.method == 'POST':
        score_value = request.form.get('score', '').strip() or request.form.get('score_range', '').strip()
        feedback = request.form.get('feedback', '').strip()
        try:
            submission.score = float(score_value) if score_value else None
        except ValueError:
            flash('评分必须是数字。', 'danger')
            return render_template(
                'grade/grade_detail.html',
                submission=submission_to_dict(submission),
                suggestion=suggestion,
                feedback_logs=[feedback_log_to_dict(log) for log in existing_logs],
            )
        submission.feedback = feedback
        # 教师保存批改后清除缓存，下次打开时重新生成（结合最新评分）
        submission.ai_feedback_cache = None
        log_feedback_action(submission, current_user, submission.score, feedback, suggestion)
        db.session.commit()
        flash('批改已保存。', 'success')
        return redirect_with_tab('grade_list', assignment_id=submission.assignment_id)

    return render_template(
        'grade/grade_detail.html',
        submission=submission_to_dict(submission),
        suggestion=suggestion,
        feedback_logs=[feedback_log_to_dict(log) for log in existing_logs],
    )


@app.route('/grade/logs')
@login_required('teacher')
def grade_logs():
    current_user = get_current_user()
    assignment_id = request.args.get('assignment_id', type=int)

    query = FeedbackLog.query.filter_by(teacher_id=current_user.id)
    if assignment_id:
        query = query.filter_by(assignment_id=assignment_id)

    logs = query.order_by(FeedbackLog.created_at.desc()).all()
    return render_template(
        'grade/feedback_logs.html',
        logs=[feedback_log_to_dict(log) for log in logs],
        assignment_id=assignment_id,
        log_count=len(logs),
    )


@app.route('/grade/logs/export')
@login_required('teacher')
def grade_logs_export():
    current_user = get_current_user()
    assignment_id = request.args.get('assignment_id', type=int)

    query = FeedbackLog.query.filter_by(teacher_id=current_user.id)
    if assignment_id:
        query = query.filter_by(assignment_id=assignment_id)

    logs = query.order_by(FeedbackLog.created_at.desc()).all()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'created_at',
        'student',
        'assignment',
        'analysis_mode',
        'score',
        'suggestion_title',
        'suggestion_text',
        'feedback',
    ])
    for log in logs:
        payload = feedback_log_to_dict(log)
        writer.writerow([
            payload['created_at'],
            payload['student'],
            payload['assignment'],
            payload['analysis_mode_label'],
            payload['score'] if payload['score'] is not None else '',
            payload['suggestion_title'],
            payload['suggestion_text'],
            payload['feedback'],
        ])

    response = Response(output.getvalue(), mimetype='text/csv')
    response.charset = 'utf-8'
    filename_suffix = f'_assignment_{assignment_id}' if assignment_id else ''
    response.headers['Content-Disposition'] = f'attachment; filename=feedback_logs{filename_suffix}.csv'
    return response


@app.route('/grade/statistics/<int:assignment_id>')
@login_required('teacher')
def grade_statistics(assignment_id):
    current_user = get_current_user()
    selected_course_id = request.args.get('course_id', type=int)
    requested_assignment_id = request.args.get('assignment_id', type=int) or assignment_id
    context = build_grade_statistics_context(current_user, requested_assignment_id, selected_course_id)
    return render_template(
        'grade/statistics.html',
        **context,
    )


@app.route('/grade/export/<int:assignment_id>')
@login_required('teacher')
def grade_export(assignment_id):
    assignment = db.session.get(Assignment, assignment_id)
    if assignment is None:
        flash('作业不存在。', 'danger')
        return redirect_with_tab('teacher_courses')

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'submission_id',
        'student',
        'assignment',
        'submit_time',
        'score',
        'feedback',
        'similarity_score',
        'similar_to_submission_id',
    ])

    for submission in Submission.query.filter_by(assignment_id=assignment_id).order_by(Submission.submit_time.asc()).all():
        writer.writerow([
            submission.id,
            submission.student.username if submission.student else '',
            submission.assignment.title if submission.assignment else '',
            format_datetime(submission.submit_time),
            submission.score if submission.score is not None else '',
            submission.feedback or '',
            submission.similarity_score if submission.similarity_score is not None else '',
            submission.similar_to_submission_id if submission.similar_to_submission_id is not None else '',
        ])

    response = Response(output.getvalue(), mimetype='text/csv')
    response.charset = 'utf-8'
    response.headers['Content-Disposition'] = f'attachment; filename=assignment_{assignment_id}_submissions.csv'
    return response


def _call_compare_llm(submission, other_submission, analysis, filename):
    """调用 LLM 对两份提交内容做针对性对比分析。

    只传递结构化的对比数据（共享句/独有句/结构差异），不传完整文本，
    由 LLM 生成简洁的对比结论。
    """
    from llm_feedback import _truncate_content

    is_code = os.path.splitext(filename)[1].lower() in {
        '.py', '.java', '.c', '.cpp', '.cc', '.h', '.hpp', '.js', '.ts',
        '.jsx', '.tsx', '.html', '.css', '.sql', '.sh', '.php', '.go', '.rs', '.rb',
    }
    mode_cn = '代码' if is_code else '文档'

    # 构建结构化上下文
    ctx_lines = [
        f'两份{mode_cn}提交的相似度对比分析：',
        f'整体相似度：{analysis["overall_similarity"]:.1f}%',
        f'',
        f'--- 结构对比 ---',
        f'提交A：{analysis["structure"]["chars_a"]}字符, {analysis["structure"]["lines_a"]}行',
        f'提交B：{analysis["structure"]["chars_b"]}字符, {analysis["structure"]["lines_b"]}行',
    ]

    if analysis['shared_count'] > 0:
        ctx_lines.append(f'')
        ctx_lines.append(f'共发现 {analysis["shared_count"]} 处相似内容，示例：')
        for i, ex in enumerate(analysis['shared_examples'][:3]):
            ctx_lines.append(f'  {i+1}. {ex}')

    if analysis['unique_a_count'] > 0 and analysis['unique_a_examples']:
        ctx_lines.append(f'')
        ctx_lines.append(f'提交A独有内容（{analysis["unique_a_count"]}处），示例：')
        for i, ex in enumerate(analysis['unique_a_examples'][:2]):
            ctx_lines.append(f'  - {ex}')

    if analysis['unique_b_count'] > 0 and analysis['unique_b_examples']:
        ctx_lines.append(f'')
        ctx_lines.append(f'提交B独有内容（{analysis["unique_b_count"]}处），示例：')
        for i, ex in enumerate(analysis['unique_b_examples'][:2]):
            ctx_lines.append(f'  - {ex}')

    # 代码结构
    if analysis.get('code_details') and not analysis['code_details'].get('parse_error'):
        cd = analysis['code_details']
        ctx_lines.append(f'')
        ctx_lines.append(f'--- 代码结构对比 ---')
        if cd.get('common_funcs'):
            ctx_lines.append(f'共同函数：{", ".join(cd["common_funcs"][:8])}')
        if cd.get('only_a_funcs'):
            ctx_lines.append(f'仅A有函数：{", ".join(cd["only_a_funcs"][:5])}')
        if cd.get('only_b_funcs'):
            ctx_lines.append(f'仅B有函数：{", ".join(cd["only_b_funcs"][:5])}')
        if cd.get('common_imports'):
            ctx_lines.append(f'共同导入：{", ".join(cd["common_imports"][:8])}')

    context = '\n'.join(ctx_lines)

    system_prompt = (
        f'你是一位批改作业的助教。请根据两份{mode_cn}提交的对比数据，用中文写一段简洁具体的对比分析（50-100字）。\n'
        '要求：\n'
        '1. 指出具体哪些内容相似、哪些不同\n'
        '2. 对相似度给出合理判断（是正常参考还是明显雷同）\n'
        '3. 不要说套话，直接针对内容说\n'
        '输出 JSON：{"headline":"10字以内标题","body":"对比分析正文","level":"info|warning|danger"}\n'
        'level 判断标准：相似度<40%用info，40-70%用warning，>70%用danger'
    )

    try:
        from openai import OpenAI
        client = OpenAI(
            api_key=llm_client.api_key,
            base_url=llm_client.base_url,
            timeout=llm_client.timeout,
            max_retries=1,
        )
        response = client.chat.completions.create(
            model=llm_client.model,
            messages=[
                {'role': 'system', 'content': system_prompt},
                {'role': 'user', 'content': context},
            ],
            temperature=0.3,
            max_tokens=300,
            response_format={'type': 'json_object'},
        )
        raw = response.choices[0].message.content or ''
    except Exception:
        return None

    import json
    try:
        text = raw.strip()
        if text.startswith('```'):
            lines = text.splitlines()
            text = '\n'.join(lines[1:-1]) if len(lines) >= 3 else text.strip('`')
        data = json.loads(text)
        return {
            'headline': str(data.get('headline', '对比分析')),
            'body': str(data.get('body', '')),
            'level': str(data.get('level', 'info')),
        }
    except (json.JSONDecodeError, KeyError):
        return None


@app.route('/submission/compare/<int:id>/export')
@login_required()
def compare_submission_export(id):
    """导出相似度对比报告为 CSV 文件。"""
    current_user = get_current_user()
    submission = db.session.get(Submission, id)
    if submission is None:
        flash('提交记录不存在。', 'danger')
        return redirect_with_tab('my_submissions')

    if current_user.role != 'teacher' and submission.student_id != current_user.id:
        flash('无权限查看该提交。', 'danger')
        return redirect_with_tab('my_submissions')

    other_id = request.args.get('other_id', type=int)
    if other_id is not None and current_user.role == 'teacher':
        other_submission = db.session.get(Submission, other_id)
    else:
        other_submission = submission.similar_to_submission

    if other_submission is None:
        flash('该提交没有相似度对比目标。', 'info')
        return redirect_with_tab('view_submission', id=id)

    if current_user.role != 'teacher' and other_submission.student_id != current_user.id:
        flash('无权限查看对比提交。', 'danger')
        return redirect_with_tab('my_submissions')

    overall_similarity = round(submission.similarity_score or 0, 1)
    filename = os.path.basename(submission.file_path or '')
    mode_label = analysis_mode_label(submission.file_path)
    try:
        compare_analysis = build_compare_analysis(
            submission.content_text or '',
            other_submission.content_text or '',
            filename,
            overall_similarity,
        )
    except Exception:
        compare_analysis = None

    output = io.StringIO()
    writer = csv.writer(output)

    # ——— 报告头 ———
    writer.writerow(['相似度对比报告'])
    writer.writerow(['分析方式', mode_label])
    writer.writerow(['整体相似度', f'{overall_similarity}%'])
    writer.writerow([])

    # ——— 提交双方基本信息 ———
    writer.writerow(['提交 A', '', '提交 B', ''])
    writer.writerow(['学生', submission.student.username if submission.student else '',
                     '学生', other_submission.student.username if other_submission.student else ''])
    writer.writerow(['作业', submission.assignment.title if submission.assignment else '',
                     '作业', other_submission.assignment.title if other_submission.assignment else ''])
    writer.writerow(['提交时间', format_datetime(submission.submit_time),
                     '提交时间', format_datetime(other_submission.submit_time)])
    writer.writerow(['得分', submission.score or '未评分',
                     '得分', other_submission.score or '未评分'])
    writer.writerow(['文件', os.path.basename(submission.file_path or ''),
                     '文件', os.path.basename(other_submission.file_path or '')])
    writer.writerow([])

    if compare_analysis:
        st = compare_analysis['structure']
        # ——— 结构对比 ———
        writer.writerow(['结构对比', '提交 A', '提交 B'])
        writer.writerow(['字符数', st['chars_a'], st['chars_b']])
        writer.writerow(['有效行数', st['lines_a'], st['lines_b']])
        writer.writerow(['句子数', st['sentences_a'], st['sentences_b']])
        writer.writerow([])

        # ——— 共享内容 ———
        writer.writerow(['相似内容', f'共 {compare_analysis["shared_count"]} 处'])
        for ex in compare_analysis.get('shared_examples', []):
            writer.writerow(['', ex])
        writer.writerow([])

        # ——— 独有内容 ———
        writer.writerow(['仅A有内容', f'共 {compare_analysis["unique_a_count"]} 处'])
        for ex in compare_analysis.get('unique_a_examples', []):
            writer.writerow(['', ex])
        writer.writerow([])
        writer.writerow(['仅B有内容', f'共 {compare_analysis["unique_b_count"]} 处'])
        for ex in compare_analysis.get('unique_b_examples', []):
            writer.writerow(['', ex])
        writer.writerow([])

        # ——— 代码结构 ———
        if compare_analysis.get('code_details') and not compare_analysis['code_details'].get('parse_error'):
            cd = compare_analysis['code_details']
            writer.writerow(['代码结构对比'])
            if cd.get('common_funcs'):
                writer.writerow(['共同函数', ', '.join(cd['common_funcs'])])
            if cd.get('only_a_funcs'):
                writer.writerow(['仅A有函数', ', '.join(cd['only_a_funcs'])])
            if cd.get('only_b_funcs'):
                writer.writerow(['仅B有函数', ', '.join(cd['only_b_funcs'])])
            if cd.get('common_imports'):
                writer.writerow(['共同导入', ', '.join(cd['common_imports'])])
            writer.writerow([])

    # ——— AI 分析 ———
    if submission.compare_analysis_cache:
        try:
            import json
            ai = json.loads(submission.compare_analysis_cache)
            writer.writerow(['AI 综合分析', ai.get('level', '')])
            writer.writerow(['标题', ai.get('headline', '')])
            writer.writerow(['分析正文', ai.get('body', '')])
            writer.writerow([])
        except Exception:
            pass

    safe_title = submission.assignment.title if submission.assignment else 'comparison'
    safe_title = ''.join(c for c in safe_title if c.isalnum() or c in ' _-').strip()[:40]

    response = Response(output.getvalue(), mimetype='text/csv')
    response.headers['Content-Disposition'] = f'attachment; filename=compare_report_{safe_title}_{submission.id}_{other_submission.id}.csv'
    response.charset = 'utf-8'
    return response


@app.route('/submission/compare/<int:id>')
@login_required()
def compare_submission(id):
    """相似度对比报告页面 — 并排展示当前提交与最相似源头的内容差异。

    - 教师可查看任意提交的对比报告
    - 学生只能查看自己提交的对比报告
    - 支持 ?other_id=<submission_id> 参数，允许对比任意两个提交（教师专用）
    """
    current_user = get_current_user()
    submission = db.session.get(Submission, id)
    if submission is None:
        flash('提交记录不存在。', 'danger')
        return redirect_with_tab('my_submissions')

    if current_user.role != 'teacher' and submission.student_id != current_user.id:
        flash('无权限查看该提交。', 'danger')
        return redirect_with_tab('my_submissions')

    # 教师可通过 other_id 参数对比任意两个提交
    other_id = request.args.get('other_id', type=int)
    if other_id is not None and current_user.role == 'teacher':
        other_submission = db.session.get(Submission, other_id)
        if other_submission is None:
            flash('指定的对比提交不存在。', 'warning')
            other_submission = submission.similar_to_submission
    else:
        other_submission = submission.similar_to_submission

    if other_submission is None:
        flash('该提交没有相似度对比目标，可能是首次提交或相似度未计算。', 'info')
        return redirect_with_tab('view_submission', id=id)

    # 权限校验：教师可看任意，学生只能看自己的两个提交
    if current_user.role != 'teacher':
        if other_submission.student_id != current_user.id:
            flash('无权限查看对比提交。', 'danger')
            return redirect_with_tab('my_submissions')

    overall_similarity = round(submission.similarity_score or 0, 1)

    left_submission = submission_to_dict(submission)
    right_submission = submission_to_dict(other_submission)

    # 文档格式预览：对 docx 文件生成 HTML 预览，保留表格、图片、标题等完整格式
    left_preview_html = ''
    right_preview_html = ''
    left_is_docx = (left_submission.get('file_ext') == '.docx')
    right_is_docx = (right_submission.get('file_ext') == '.docx')
    can_preview = left_is_docx and right_is_docx

    if can_preview:
        left_abs = os.path.join(BASE_DIR, (submission.file_path or '').replace('\\', '/'))
        right_abs = os.path.join(BASE_DIR, (other_submission.file_path or '').replace('\\', '/'))
        try:
            left_preview_html = convert_docx_to_html(left_abs)
        except Exception:
            left_preview_html = '<p class="text-danger">左侧文档预览生成失败。</p>'
        try:
            right_preview_html = convert_docx_to_html(right_abs)
        except Exception:
            right_preview_html = '<p class="text-danger">右侧文档预览生成失败。</p>'

    # 对两份文本做实打实的内容对比分析
    filename = os.path.basename(submission.file_path or '')
    compare_analysis = build_compare_analysis(
        submission.content_text or '',
        other_submission.content_text or '',
        filename,
        overall_similarity,
    )

    # — 尝试调用 LLM（带缓存，避免重复消耗 API Key）—
    force_refresh = request.args.get('refresh') == '1'
    compare_ai = None
    if not force_refresh and submission.compare_analysis_cache:
        try:
            import json
            compare_ai = json.loads(submission.compare_analysis_cache)
        except Exception:
            compare_ai = None

    if compare_ai is None and llm_client.enabled and compare_analysis:
        try:
            compare_ai = _call_compare_llm(submission, other_submission, compare_analysis, filename)
            if compare_ai:
                import json
                submission.compare_analysis_cache = json.dumps(compare_ai, ensure_ascii=False)
                db.session.commit()
        except Exception:
            compare_ai = None

    return render_template(
        'submission/compare.html',
        left=left_submission,
        right=right_submission,
        stats={'overall_similarity': overall_similarity},
        can_preview=can_preview,
        left_preview_html=left_preview_html,
        right_preview_html=right_preview_html,
        compare_analysis=compare_analysis,
        compare_ai=compare_ai,
    )


if __name__ == '__main__':
    app.run(debug=True)
