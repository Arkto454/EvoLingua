CLOUD_TIMEOUT_SECONDS = 25.0
OLLAMA_TIMEOUT_SECONDS = 120.0


def make_openai_completer(*, base_url, model, api_key, timeout_seconds=CLOUD_TIMEOUT_SECONDS):
    from urllib.parse import urlsplit

    from openai import OpenAI

    client = OpenAI(
        base_url=base_url,
        api_key=api_key,
        timeout=timeout_seconds,
        max_retries=0,
    )

    options = {}
    if base_url and urlsplit(base_url).hostname == "api.deepseek.com":
        options = {"extra_body": {"thinking": {"type": "disabled"}}, "max_tokens": 4096}

    def complete(messages):
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            stream=False,
            **options,
        )

        if not response.choices:
            raise ValueError("模型没有返回任何候选结果")

        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise ValueError("译文被截断，请缩短文本后重试。")
        if choice.finish_reason != "stop":
            raise ValueError("模型未正常完成翻译，请重试。")
        return choice.message.content

    return complete


def _split_messages(messages):
    system_parts = []
    conversation = []

    for message in messages:
        if message["role"] == "system":
            system_parts.append(message["content"])
        else:
            conversation.append(message)

    return "\n\n".join(system_parts), conversation


def make_anthropic_completer(*, base_url, model, api_key, timeout_seconds=CLOUD_TIMEOUT_SECONDS):
    from anthropic import Anthropic

    client = Anthropic(
        base_url=base_url,
        api_key=api_key,
        timeout=timeout_seconds,
        max_retries=0,
    )

    def complete(messages):
        system, conversation = _split_messages(messages)

        response = client.messages.create(
            model=model,
            system=system,
            messages=conversation,
            max_tokens=4096,
        )

        if response.stop_reason in (
            "max_tokens",
            "model_context_window_exceeded",
        ):
            raise ValueError("译文被截断，请缩短文本后重试。")

        if response.stop_reason != "end_turn":
            raise ValueError("模型未正常完成翻译，请重试。")

        return "".join(
            block.text
            for block in response.content
            if block.type == "text"
        )

    return complete


def make_gemini_completer(*, base_url, model, api_key, timeout_seconds=CLOUD_TIMEOUT_SECONDS):
    from google import genai
    from google.genai import types

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            base_url=base_url,
            timeout=round(timeout_seconds * 1000),
        ),
    )

    def complete(messages):
        system, conversation = _split_messages(messages)

        contents = [
            types.Content(
                role="model" if message["role"] == "assistant" else "user",
                parts=[types.Part.from_text(text=message["content"])],
            )
            for message in conversation
        ]

        response = client.models.generate_content(
            model=model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=system,
            ),
        )

        if not response.candidates:
            raise ValueError("模型没有返回任何候选结果。")

        candidate = response.candidates[0]

        if candidate.finish_reason == types.FinishReason.MAX_TOKENS:
            raise ValueError("译文被截断，请缩短文本后重试。")

        if candidate.finish_reason != types.FinishReason.STOP:
            raise ValueError("模型未正常完成翻译，请重试。")

        return response.text

    return complete


def make_ollama_completer(*, base_url, model, timeout_seconds=OLLAMA_TIMEOUT_SECONDS):
    from ollama import Client

    client = Client(
        host=base_url or "http://127.0.0.1:11434",
        timeout=timeout_seconds,
    )

    def complete(messages):
        response = client.chat(
            model=model,
            messages=messages,
            stream=False,
        )

        if response.done_reason == "length":
            raise ValueError("译文被截断，请缩短文本后重试。")

        if response.done is not True or response.done_reason != "stop":
            raise ValueError("模型未正常完成翻译，请重试。")

        return response.message.content

    return complete


def make_completer(*, api_type, model, base_url=None, api_key=None, timeout_seconds=None):
    timeout_options = {} if timeout_seconds is None else {"timeout_seconds": timeout_seconds}
    if api_type == "openai":
        return make_openai_completer(
            base_url=base_url,
            model=model,
            api_key=api_key,
            **timeout_options,
        )

    if api_type == "anthropic":
        return make_anthropic_completer(
            base_url=base_url,
            model=model,
            api_key=api_key,
            **timeout_options,
        )

    if api_type == "gemini":
        return make_gemini_completer(
            base_url=base_url,
            model=model,
            api_key=api_key,
            **timeout_options,
        )

    if api_type == "ollama":
        return make_ollama_completer(
            base_url=base_url,
            model=model,
            **timeout_options,
        )

    raise ValueError(f"不支持的接口类型：{api_type}")
