"""Run a single queued task in its own interpreter after the MCP call returns."""
import json
import os
import sys

from . import worker as w


def run(fd, slot, job):
    task, fields = job["task"], job["fields"]
    folder = w.task_dir(task)
    if not os.path.samestat(folder.stat(), os.fstat(fd)) or not w.acquire(fd):
        raise RuntimeError("Invalid task directory lock")
    try:
        if type(job["generation"]) is not int or os.pread(slot, 85, 0)[20:] != w._queue_key(task):
            raise w.Problem("下载队列记录异常")
        w.guard = w.AccountGuard(w.ROOT, job["generation"])
        with w._DownloadTicket(w.ROOT, task, w.guard, slot, job["position"]) as ticket:
            if ticket.queued:
                w.record(folder, fields, "running")
            if task.startswith("cv"):
                body = w.ArticleBody()
                body.parts, body.images = job["parts"], job["images"]
                result = w.archive_article(folder, job["info"], body, fields["include_images"])
            else:
                result = w.finish_video(folder, fields, ticket, job)
            w.record(folder, fields, "completed", **result)
    except w.GuardStop as exc:
        w.record(folder, fields, "paused", reason=str(exc))
    except Exception as exc:
        reason = str(exc) if isinstance(exc, w.Problem) else "任务执行或文件校验失败"
        w.record(folder, fields, "failed", reason=reason)


if __name__ == "__main__":
    os.umask(0o077)
    run(int(sys.argv[1]), int(sys.argv[2]), json.loads(sys.stdin.buffer.read((32 << 20) + 1)))
