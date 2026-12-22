"""A small LangGraph agent that talks to the lakehouse through MCP."""
import sys
from pathlib import Path
from langchain_core.messages import SystemMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_mcp_adapters.tools import load_mcp_tools
from langchain_ollama import ChatOllama
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition

SYSTEM = ("You answer questions about a lakehouse using the tools. Call describe_table before you query a table. "
          "Finish with a short answer that states the number or fact asked for.")

def client(mode: str) -> MultiServerMCPClient:
    server = str(Path(__file__).with_name("server.py"))
    return MultiServerMCPClient({"lakehouse": {
        "transport": "stdio", "command": sys.executable, "args": [server], "env": {"MODE": mode}}})

def graph(tools, model: str, seed: int, reasoning: bool = False):
    llm = ChatOllama(model=model, temperature=0.3, seed=seed, num_ctx=16384, reasoning=reasoning).bind_tools(tools)

    async def think(state):
        return {"messages": [await llm.ainvoke([SystemMessage(SYSTEM), *state["messages"]])]}

    g = StateGraph(MessagesState)
    g.add_node("think", think)
    g.add_node("tools", ToolNode(tools))
    g.add_edge(START, "think")
    g.add_conditional_edges("think", tools_condition)
    g.add_edge("tools", "think")
    return g.compile()
