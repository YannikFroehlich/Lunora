"""Gunicorn reads this file from the working directory; options on the command line win over it."""


def post_worker_init(worker):
    from app.services.realtime import bind_worker

    bind_worker(threads=worker.cfg.threads, is_alive=lambda: worker.alive)
