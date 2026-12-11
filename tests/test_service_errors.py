"""Model failure diagnostics with mocked completions; no database or network calls."""

import unittest
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient
from openai import APIConnectionError, APIStatusError, APITimeoutError

from backend import service


class ServiceErrorTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(service.app, base_url=service.LOCAL_ORIGIN)
        self.addCleanup(self.client.close)
        self.payload = {
            "text": "SOURCE_SENTINEL: Water the seedlings gently.",
            "context": "CONTEXT_SENTINEL: Garden care.",
            "target": "简体中文", "operation": "test",
            "api_type": "openai", "model": "mock-model",
            "base_url": "https://model.example.invalid/v1",
            "api_key": "KEY_SENTINEL_NOT_REAL",
        }
        self.request = httpx.Request(
            "POST", "https://model.example.invalid/v1?token=URL_SENTINEL",
            headers={"Authorization": "Bearer HEADER_SENTINEL"},
        )

    def post_failure(self, error, *, setup=False, retry=False):
        fail = Mock(side_effect=error)
        with patch.object(service, "make_completer", side_effect=error if setup else None,
                          return_value=fail), \
                patch.object(service, "perf_counter", side_effect=[100.0, 101.0, 125.125]
                             if retry else [100.0, 125.125]), \
                self.assertLogs(service.logger, level="WARNING") as logs:
            response = self.client.post("/translate", json=self.payload,
                                        headers={"Origin": service.LOCAL_ORIGIN})
        self.assertEqual(fail.call_count, 0 if setup else (2 if retry else 1))
        self.assertEqual(len(logs.records), 1)
        record = logs.records[0]
        self.assertIsNone(record.exc_info)
        message = record.getMessage()
        self.assertIn(f"type={type(error).__name__}", message)
        self.assertIn("elapsed=25.125s", message)
        for sentinel in ("KEY_SENTINEL", "SOURCE_SENTINEL", "CONTEXT_SENTINEL",
                         "URL_SENTINEL", "HEADER_SENTINEL", "BODY_SENTINEL", "ERROR_SENTINEL"):
            self.assertNotIn(sentinel, message)
        return response, message

    def test_sdk_wrapped_timeout_is_distinct_from_connection_failure(self):
        error = APITimeoutError(self.request)
        error.__cause__ = httpx.ReadTimeout("ERROR_SENTINEL", request=self.request)
        response, log = self.post_failure(error)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], "模型服务响应超时，请稍后重试。")
        self.assertIn("cause=ReadTimeout", log)
        self.assertIn("upstream_status=-", log)

    def test_two_sdk_wrapped_connection_failures_end_with_the_connection_error(self):
        error = APIConnectionError(message="ERROR_SENTINEL", request=self.request)
        error.__cause__ = httpx.ConnectError("ERROR_SENTINEL", request=self.request)
        response, log = self.post_failure(error, retry=True)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], "无法连接模型服务，请检查网络或代理后重试。")
        self.assertIn("cause=ConnectError", log)

    def test_direct_transport_errors_are_identified(self):
        for error, expected, retry in (
            (TimeoutError("ERROR_SENTINEL"), "模型服务响应超时，请稍后重试。", False),
            (httpx.ConnectTimeout("ERROR_SENTINEL"), "模型服务响应超时，请稍后重试。", False),
            (ConnectionError("ERROR_SENTINEL"), "无法连接模型服务，请检查网络或代理后重试。", True),
            (httpx.ProxyError("ERROR_SENTINEL"), "无法连接模型服务，请检查网络或代理后重试。", False),
        ):
            with self.subTest(error=type(error).__name__):
                response, _ = self.post_failure(error, retry=retry)
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json()["detail"], expected)

    def test_connection_retry_uses_only_the_remaining_time(self):
        complete = Mock(side_effect=[httpx.ReadError("lost response"), "轻轻浇水。"])
        with patch.object(service, "make_completer", return_value=complete) as factory, \
                patch.object(service, "perf_counter", side_effect=[100.0, 130.0]):
            response = self.client.post("/translate", json=self.payload,
                                        headers={"Origin": service.LOCAL_ORIGIN})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(factory.call_args.kwargs["timeout_seconds"], 3.0)
        self.assertEqual(complete.call_args_list[0], complete.call_args_list[1])

    def test_connection_retry_is_skipped_when_time_budget_is_spent(self):
        complete = Mock(side_effect=httpx.ConnectError("no connection"))
        with patch.object(service, "make_completer", return_value=complete) as factory, \
                patch.object(service, "perf_counter", side_effect=[100.0, 133.0, 133.0]), \
                self.assertLogs(service.logger, level="WARNING"):
            response = self.client.post("/translate", json=self.payload,
                                        headers={"Origin": service.LOCAL_ORIGIN})
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], "无法连接模型服务，请检查网络或代理后重试。")
        factory.assert_called_once()
        complete.assert_called_once()

    def test_upstream_status_is_logged_separately_from_local_502(self):
        messages = {
            401: "API Key 无效。", 402: "账户余额不足。",
            403: "模型服务拒绝访问，请检查 API Key 权限。",
            404: "模型或接口不存在，请检查配置。",
            429: "请求过于频繁，请稍后重试。",
            408: "模型服务响应超时，请稍后重试。",
            504: "模型服务响应超时，请稍后重试。",
            500: "模型服务返回 HTTP 500，请稍后重试。",
            503: "模型服务返回 HTTP 503，请稍后重试。",
        }
        for status, expected in messages.items():
            with self.subTest(status=status):
                upstream = httpx.Response(status, request=self.request, text="BODY_SENTINEL")
                error = APIStatusError("ERROR_SENTINEL", response=upstream, body="BODY_SENTINEL")
                response, log = self.post_failure(error)
                self.assertEqual(response.status_code, 502)
                self.assertEqual(response.json()["detail"], expected)
                self.assertIn(f"upstream_status={status}", log)

    def test_httpx_status_and_other_provider_code_are_supported(self):
        upstream = httpx.Response(503, request=self.request)
        for error in (
            httpx.HTTPStatusError("ERROR_SENTINEL", request=self.request, response=upstream),
            type("ProviderError", (Exception,), {"code": 503})("ERROR_SENTINEL"),
        ):
            with self.subTest(error=type(error).__name__):
                response, log = self.post_failure(error)
                self.assertEqual(response.json()["detail"], "模型服务返回 HTTP 503，请稍后重试。")
                self.assertIn("upstream_status=503", log)

    def test_unknown_error_does_not_expose_exception_or_invalid_status(self):
        error = RuntimeError("ERROR_SENTINEL KEY_SENTINEL_NOT_REAL SOURCE_SENTINEL")
        error.code = "KEY_SENTINEL_NOT_REAL"
        response, log = self.post_failure(error)
        self.assertEqual(response.status_code, 502)
        self.assertEqual(response.json()["detail"], "模型请求失败，请查看本机服务日志后重试。")
        self.assertIn("upstream_status=-", log)

    def test_validation_message_and_missing_package_behavior_are_preserved(self):
        for error, status, expected in (
            (ValueError("译文被截断，请缩短文本后重试。"), 502, "译文被截断，请缩短文本后重试。"),
            (ModuleNotFoundError("ERROR_SENTINEL", name="missing_provider"), 503,
             "本机服务缺少 Python 包 missing_provider。"),
        ):
            with self.subTest(error=type(error).__name__):
                response, _ = self.post_failure(error, setup=isinstance(error, ModuleNotFoundError))
                self.assertEqual(response.status_code, status)
                self.assertEqual(response.json()["detail"], expected)

    def test_success_still_returns_translation_without_failure_log(self):
        with patch.object(service, "make_completer", return_value=lambda _: "轻轻浇水。"), \
                self.assertNoLogs(service.logger, level="WARNING"):
            response = self.client.post("/translate", json=self.payload,
                                        headers={"Origin": service.LOCAL_ORIGIN})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"translation": "轻轻浇水。", "source": "model"})


if __name__ == "__main__":
    unittest.main()
