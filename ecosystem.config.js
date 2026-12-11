module.exports = {
  apps: [{
    name: "lottie",
    cwd: "./app",
    script: "../venv/bin/uvicorn",
    args: "main:app --host 127.0.0.1 --port 8000 --workers 4",
    interpreter: "none",
    autorestart: true,
    max_restarts: 10,
    max_memory_restart: "2G",
    env: { PYTHONUNBUFFERED: "1" },
  }],
};
