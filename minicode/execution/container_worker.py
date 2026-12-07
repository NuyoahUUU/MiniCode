"""Image-local, credential-free native tool entrypoint. Never runs on host."""
import json
from pathlib import Path
import sys

from minicode.security.policy import SecurityPolicy
from minicode.tools.base import ToolContext
from minicode.tools.file_tools import ReadFileTool, ListFilesTool, GrepCodeTool
from minicode.tools.patch_tools import ApplyPatchTool


def main():
    payload = json.loads(sys.argv[1])
    tools = {t.name:t for t in (ReadFileTool(),ListFilesTool(),GrepCodeTool(),ApplyPatchTool())}
    workspace = Path('/workspace')
    context = ToolContext(workspace=workspace,policy=SecurityPolicy(workspace))
    result = tools[payload['tool']].invoke(context,payload['arguments'])
    print(result.model_dump_json())


if __name__=='__main__':
    main()
