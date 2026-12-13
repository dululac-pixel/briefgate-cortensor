FROM python:3.12-slim
WORKDIR /app
# Web service is stdlib-only; openminion (requirements.txt) is only needed
# for the agent-narration CLI modes, not for serving the UI.
COPY briefgate.py webapp.py sample-brief.md ./
COPY examples ./examples
USER nobody
ENV PORT=8000
EXPOSE 8000
CMD ["python", "webapp.py"]
