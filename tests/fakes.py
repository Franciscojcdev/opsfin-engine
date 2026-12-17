"""Fake Anthropic and Pinecone clients. They return canned answers and record what they were
asked, so the tests exercise our code around the API without network, keys or cost."""

from types import SimpleNamespace


class FakeMessages:
    def __init__(self, tool_input):
        self.tool_input = tool_input
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        block = SimpleNamespace(type="tool_use", name=kwargs["tool_choice"]["name"],
                                input=dict(self.tool_input))
        return SimpleNamespace(content=[block])


class FakeAnthropic:
    """Stands in for anthropic.Anthropic(): client.messages.create(...) returns one tool_use
    block whose input is the dict given here."""

    def __init__(self, tool_input):
        self.messages = FakeMessages(tool_input)


class FakePineconeIndex:
    """Stands in for a Pinecone index handle: search() returns the hits given here."""

    def __init__(self, hits):
        self.hits = hits
        self.calls = []

    def search(self, namespace, query):
        self.calls.append({"namespace": namespace, "query": query})
        return {"result": {"hits": self.hits[: query["top_k"]]}}
