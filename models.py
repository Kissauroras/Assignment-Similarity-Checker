from flask_sqlalchemy import SQLAlchemy
from datetime import datetime

db = SQLAlchemy()


student_course = db.Table(
    'student_course',
    db.Column('student_id', db.Integer, db.ForeignKey('user.id'), primary_key=True),
    db.Column('course_id', db.Integer, db.ForeignKey('course.id'), primary_key=True),
)


class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)

    courses = db.relationship('Course', backref='teacher', lazy=True)
    submissions = db.relationship('Submission', backref='student', lazy=True)
    enrolled_courses = db.relationship(
        'Course',
        secondary=student_course,
        backref=db.backref('students', lazy='select'),
        lazy='select',
    )


class Course(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)

    assignments = db.relationship('Assignment', backref='course', lazy=True)


class Assignment(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey('course.id'), nullable=False)
    title = db.Column(db.String(200), nullable=False)
    deadline = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    description = db.Column(db.Text, nullable=True)

    submissions = db.relationship('Submission', backref='assignment', lazy=True)


class Submission(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    assignment_id = db.Column(db.Integer, db.ForeignKey('assignment.id'), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    file_path = db.Column(db.String(255), nullable=False)
    content_text = db.Column(db.Text, nullable=True)
    submit_time = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    score = db.Column(db.Float, nullable=True)
    feedback = db.Column(db.Text, nullable=True)
    similarity_score = db.Column(db.Float, nullable=True)
    similar_to_submission_id = db.Column(db.Integer, db.ForeignKey('submission.id'), nullable=True)
    is_late = db.Column(db.Boolean, default=False, nullable=False)  # 是否补交（截止时间后提交）
    # LLM 缓存：首次生成后存储 JSON，后续访问直接读缓存，避免重复消耗 API Key
    ai_feedback_cache = db.Column(db.Text, nullable=True)
    compare_analysis_cache = db.Column(db.Text, nullable=True)

    similar_to_submission = db.relationship('Submission', remote_side=[id], uselist=False)


class FeedbackLog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    submission_id = db.Column(db.Integer, db.ForeignKey('submission.id'), nullable=False)
    teacher_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=False)
    assignment_id = db.Column(db.Integer, db.ForeignKey('assignment.id'), nullable=False)
    score = db.Column(db.Float, nullable=True)
    feedback = db.Column(db.Text, nullable=True)
    suggestion_title = db.Column(db.String(120), nullable=False)
    suggestion_text = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    submission = db.relationship('Submission', foreign_keys=[submission_id], lazy='joined')
    teacher = db.relationship('User', foreign_keys=[teacher_id], lazy='joined')
    assignment = db.relationship('Assignment', foreign_keys=[assignment_id], lazy='joined')


def init_db(app, reset=False):
    with app.app_context():
        if reset:
            db.drop_all()
        db.create_all()
        # 兼容旧数据库：为新加列执行 ALTER TABLE（SQLite 仅添加不存在的列）
        try:
            db.session.execute(db.text(
                "ALTER TABLE submission ADD COLUMN ai_feedback_cache TEXT"
            ))
        except Exception:
            pass
        try:
            db.session.execute(db.text(
                "ALTER TABLE submission ADD COLUMN compare_analysis_cache TEXT"
            ))
        except Exception:
            pass
        try:
            db.session.execute(db.text(
                "ALTER TABLE submission ADD COLUMN is_late BOOLEAN NOT NULL DEFAULT 0"
            ))
        except Exception:
            pass
        db.session.commit()
