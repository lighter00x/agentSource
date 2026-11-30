"""能力披露层：能力索引、CapabilityRouter、元工具与 DisclosureToolset。

prompt 组装基础设施（token 估算、PromptAssembler）已下沉到 `drugpaper.compose`，
供本层与 skill 侧共用，保持依赖单向：skills / capabilities / agent → compose。
"""
