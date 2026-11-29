# Campus Classroom — Cream & Brown Edition

A Flask-based classroom attendance starter with separate teacher/student accounts, schedules, GPS check-in/check-out, attendance status, and teacher attendance views.

## Run locally

1. Install Python 3.10 or newer.
2. Create and activate a virtual environment.
3. Install dependencies: `pip install -r requirements.txt`
4. Copy `.env.example` to `.env` and set your own `SECRET_KEY` and `TEACHER_CODE`.
5. Run: `python app.py`
6. Open `http://127.0.0.1:5000`.

By default, the app uses SQLite locally. Set `DATABASE_URL` to your PostgreSQL connection string for deployment.

## Important notes
- GPS check-in requires browser location permission and a secure context (HTTPS in production).
- Change the default teacher code and secret key before deployment.
- `CAMPUS_RADIUS_METERS` controls the allowed radius around the configured coordinates.
- This is an independent student project, not an official PUP service.
- Review and test all routes and database behavior before deploying. The app has been reconstructed as a standalone edition and is not byte-for-byte identical to the original repository.
