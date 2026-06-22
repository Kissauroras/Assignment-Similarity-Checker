from datetime import datetime, timedelta
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

from app import app
from models import db, User, Course, Assignment

with app.app_context():
    teacher = User.query.filter_by(username='seed_teacher_20260530').first()
    if teacher is None:
        teacher = User(username='seed_teacher_20260530', password='123456', role='teacher')
        db.session.add(teacher)
        db.session.commit()

    course = Course.query.filter_by(name='统计验证课程', teacher_id=teacher.id).first()
    if course is None:
        course = Course(name='统计验证课程', teacher_id=teacher.id)
        db.session.add(course)
        db.session.commit()

    assignment = Assignment.query.filter_by(title='统计验证作业', course_id=course.id).first()
    if assignment is None:
        assignment = Assignment(
            course_id=course.id,
            title='统计验证作业',
            deadline=datetime.utcnow() + timedelta(days=7),
            description='用于验证统计页',
        )
        db.session.add(assignment)
        db.session.commit()

    print({'teacher': teacher.username, 'course_id': course.id, 'assignment_id': assignment.id})
