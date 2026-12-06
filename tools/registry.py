import inspect


class ToolRegistry:
  def __init__(self):
    self.tools = {}

  def register(self, function, declaration):
    name = declaration["name"]

    self.tools[name] = {
      "function": function,
      "declaration": declaration
    }

  def get_declarations(self):
    return [
      tool["declaration"]
      for tool in self.tools.values()
    ]

  def validate(self, name, args):
    if name not in self.tools:
      raise ValueError(f"Unknown tool: {name}")

    function = self.tools[name]["function"]

    inspect.signature(function).bind(**args)

  def execute(self, name, args):
    try:
      self.validate(name, args)

      function = self.tools[name]["function"]
      result = function(**args)

      return {
        "success": True,
        "result": result
      }

    except Exception as e:
      return {
        "success": False,
        "error": str(e)
      }