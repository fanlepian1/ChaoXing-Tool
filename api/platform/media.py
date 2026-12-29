# -*- coding: utf-8 -*-
import os
import random
import re
import sys
import time
from hashlib import md5
from typing import Literal, Optional

import requests
from loguru import logger
from requests import RequestException
from tqdm import tqdm

from api.config import GlobalConst as gc
from api.platform.session import SessionManager, get_timestamp
from api.platform.types import StudyResult
from api.run_window import checkpoint


class MediaTasks:
    def get_enc(self, clazzId, jobid, objectId, playingTime, duration, userid):
        return md5(
            f"[{clazzId}][{userid}][{jobid}][{objectId}][{playingTime * 1000}][d_yHJ!$pdA~5][{duration * 1000}][0_{duration}]".encode()
        ).hexdigest()

    def video_progress_log(
        self,
        _session,
        _course,
        _job,
        _job_info,
        _dtoken,
        _duration,
        _playingTime,
        _type: str = "Video",
        _isdrag: int = 3,
        headers: Optional[dict] = None,
    ) -> tuple[bool, int]:

        if headers is None:
            logger.warning("null headers")
            headers = gc.VIDEO_HEADERS

        self.video_log_limiter.limit_rate(random_time=True, random_max=2)

        if "courseId" in _job["otherinfo"]:
            logger.warning("未解析到视频任务参数")
            return False, 400

        enc = self.get_enc(
            _course["clazzId"], _job["jobid"], _job["objectid"], _playingTime, _duration, self.get_uid()
        )
        params = {
            "clazzId": _course["clazzId"],
            "playingTime": _playingTime,
            "duration": _duration,
            "clipTime": f"0_{_duration}",
            "objectId": _job["objectid"],
            "otherInfo": _job["otherinfo"],
            "courseId": _course["courseId"],
            "jobid": _job["jobid"],
            "userid": self.get_uid(),
            "isdrag": _isdrag,
            "view": "pc",
            "enc": enc,
            "dtype": _type,
        }

        _url = f"https://mooc1.chaoxing.com/mooc-ans/multimedia/log/a/{_course['cpi']}/{_dtoken}"

        face_capture_enc = _job["videoFaceCaptureEnc"]
        att_duration = _job["attDuration"]
        att_duration_enc = _job["attDurationEnc"]

        if face_capture_enc:
            params["videoFaceCaptureEnc"] = face_capture_enc
        if att_duration:
            params["attDuration"] = att_duration
        if att_duration_enc:
            params["attDurationEnc"] = att_duration_enc

        rt = _job["rt"]
        if not rt:
            rt_search = re.search(r"-rt_([1d])", _job["otherinfo"])
            if rt_search:
                rt_char = rt_search.group(1)
                rt = "0.9" if rt_char == "d" else "1"
                logger.trace(f"Got rt from otherinfo: {rt}")

        if rt:
            logger.trace(f"Got rt: {rt}")
            _job["rt"] = rt
            params.update({"rt": rt, "_t": get_timestamp()})
            resp = _session.get(_url, params=params, headers=headers)
        else:
            logger.warning("Failed to get rt")
            for rt in [0.9, 1]:
                params.update({"rt": rt, "_t": get_timestamp()})
                resp = _session.get(_url, params=params, headers=headers)
                if resp.status_code == 200:
                    return resp.json()["isPassed"], 200
                # elif resp.ok:
                #    # TODO: 处理验证码
                #    pass
                elif resp.status_code == 403:
                    logger.warning("出现403报错, 正常尝试切换rt")

                else:
                    logger.warning(
                        "未知错误 jobid={}, status_code={}, 摘要:\n{}",
                        _job.get("jobid"),
                        resp.status_code,
                        resp.text[:200],
                    )
                    break

        if resp.status_code == 200:
            return resp.json()["isPassed"], 200

        elif resp.status_code == 403:
            logger.debug(
                "视频进度上报返回403, jobid={}, 摘要={}",
                _job.get("jobid"),
                resp.text[:200],
            )

            # 若出现两个rt参数都返回403的情况, 则跳过当前任务
            logger.error("出现403报错, 尝试修复无效, 正在跳过当前任务点...")

            return False, 403

        logger.error(f"未知错误: {resp.status_code}")

        return False, resp.status_code

    def _refresh_video_status(
        self, session: requests.Session, job: dict, _type: Literal["Video", "Audio"]
    ) -> Optional[dict]:
        self.rate_limiter.limit_rate(random_time=True, random_max=0.2)
        headers = gc.VIDEO_HEADERS if _type == "Video" else gc.AUDIO_HEADERS
        info_url = (
            f"https://mooc1.chaoxing.com/ananas/status/{job['objectid']}?k={self.get_fid()}&flag=normal"
        )
        try:
            resp = session.get(info_url, timeout=8, headers=headers)
        except RequestException as exc:
            logger.debug("刷新视频状态失败: {}", exc)
            return None

        if resp.status_code != 200:
            logger.debug("刷新视频状态返回码异常: {}", resp.status_code)
            return None

        try:
            data = resp.json()
        except ValueError as exc:
            logger.debug("解析视频状态响应失败: {}", exc)
            return None

        if data.get("status") == "success":
            return data

        return None

    def _recover_after_forbidden(
        self, session: requests.Session, job: dict, _type: Literal["Video", "Audio"]
    ):
        SessionManager.update_cookies()
        refreshed = self._refresh_video_status(session, job, _type)
        if refreshed:
            return refreshed

        # FIXME: Temporarily disabled for multithreading support
        if False and self.account and self.account.username and self.account.password:
            login_result = self.login(login_with_cookies=False)
            if login_result.get("status"):
                SessionManager.update_cookies()
                return self._refresh_video_status(session, job, _type)
            logger.warning("账号密码登录失败: {}", login_result.get("msg"))

        return None

    def study_video(
        self, _course, _job, _job_info, _speed: float = 1.0, _type: Literal["Video", "Audio"] = "Video"
    ) -> StudyResult:
        _session = SessionManager.get_session()

        headers = gc.VIDEO_HEADERS if _type == "Video" else gc.AUDIO_HEADERS
        _info_url = (
            f"https://mooc1.chaoxing.com/ananas/status/{_job['objectid']}?k={self.get_fid()}&flag=normal"
        )
        _video_info = _session.get(_info_url, headers=headers).json()

        if _video_info["status"] != "success":
            logger.error(f"Unknown status: {_video_info['status']}")
            return StudyResult.ERROR

        _dtoken = _video_info["dtoken"]

        # Time in the real world: last_iter, gc.THRESHOLD
        # Time in the video (can be scaled with the speed factor): duration, play_time, last_log_time, wait_time

        duration = int(_video_info["duration"])
        play_time = min(duration, max(0, int(_job.get("playTime") or 0) // 1000))
        last_log_time = 0
        last_iter = time.time()
        wait_time = int(random.uniform(30, 90))

        logger.info(f"开始任务: {_job['name']}, 总时长: {duration}s, 已进行: {play_time}s")

        forbidden_retry = 0
        max_forbidden_retry = 2

        passed, state = self.video_progress_log(
            _session, _course, _job, _job_info, _dtoken, duration, duration, _type, headers=headers, _isdrag=4
        )
        if passed:
            logger.info("任务瞬间完成: {}", _job["name"])
            return StudyResult.SUCCESS

        end_delays = iter((5, 10, 15))
        # Actions 会把每次刷新（包括其他线程写日志触发的重绘）都记录为新行。
        in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
        last_percent = -1
        with tqdm(
            total=duration,
            initial=play_time,
            desc=_job["name"],
            disable=in_actions,
            unit_scale=True,
            bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt}",
        ) as pbar:
            while True:
                checkpoint()
                if in_actions and duration > 0:
                    elapsed = min(duration, max(0, int(play_time)))
                    percent = elapsed * 100 // duration
                    if percent > last_percent:
                        last_percent = percent
                        bar = "█" * (percent // 10)
                        tqdm.write(
                            f"进度 {_job['name']}: {percent:3d}%|{bar:10}| "
                            f"{tqdm.format_interval(elapsed)}/{tqdm.format_interval(duration)}",
                            file=sys.stderr,
                        )
                if play_time - last_log_time >= wait_time or play_time == duration:
                    passed, state = self.video_progress_log(
                        _session,
                        _course,
                        _job,
                        _job_info,
                        _dtoken,
                        duration,
                        int(play_time),
                        _type,
                        headers=headers,
                    )

                    if passed:
                        break
                    if state == 403:
                        if forbidden_retry >= max_forbidden_retry:
                            logger.warning("403重试失败, 跳过当前任务")
                            return StudyResult.FORBIDDEN
                        forbidden_retry += 1
                        logger.warning(
                            "出现403报错, 正在尝试刷新会话状态 (第{}次)",
                            forbidden_retry,
                        )
                        time.sleep(random.uniform(2, 4))
                        refreshed_meta = self._recover_after_forbidden(_session, _job, _type)
                        if refreshed_meta:
                            # FIXME: if those keys aren't present, it should be considered an error rather than falling back
                            _dtoken = refreshed_meta.get("dtoken", _dtoken)
                            _duration = refreshed_meta.get("duration", duration)
                            play_time = refreshed_meta.get("playTime", play_time)

                            logger.debug("已刷新视频状态，时长 {}，进度 {}", _duration, play_time)
                            continue

                    elif state != 200:
                        return StudyResult.ERROR
                    elif play_time >= duration:
                        # 100% 只是本地计时到达片尾，平台可能还未确认完成。
                        delay = next(end_delays, None)
                        if delay is None:
                            logger.warning("平台仍未确认完成，保留为待处理并继续后续任务：{}", _job["name"])
                            return StudyResult.TIMEOUT
                        logger.info("已到片尾，等待平台确认：{}，{} 秒后重试", _job["name"], delay)
                        time.sleep(delay)
                        continue

                    wait_time = int(random.uniform(30, 90))
                    last_log_time = play_time

                    logger.trace("Progress logged")

                # Uploading the progress takes time, we assume that the video is still playing in the background, this manually calculates the time elapsed
                dt = (time.time() - last_iter) * _speed
                last_iter = time.time()
                play_time = min(duration, play_time + dt)

                if not in_actions:
                    pbar.n = int(play_time)
                    pbar.refresh()
                time.sleep(gc.THRESHOLD)

        logger.info("任务完成: {}", _job["name"])
        return StudyResult.SUCCESS
