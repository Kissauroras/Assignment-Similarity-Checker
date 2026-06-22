from app import app
from models import init_db


def init_empty_data():
    with app.app_context():
        init_db(app, reset=True)
        print('Empty database initialized successfully.')


if __name__ == '__main__':
    init_empty_data()
