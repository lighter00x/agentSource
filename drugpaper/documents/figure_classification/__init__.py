"""Document-owned, versioned classification of merged figures and tables."""

from drugpaper.agent.runner import AgentDefinition


def classifier_definition() -> AgentDefinition:
    from drugpaper.agent.state import Budget

    return AgentDefinition(
        name="figure_classifier",
        description="对宿主指定文档的合并图表分类并保存结果。",
        system_prompt="只对宿主指定的合并图表分类。先确认layout版本和区域，调用classify_figure；已有结果可用list/inspect读取。uncertain或review_required不能作为自动Skill路由结果。最后submit_answer报告真实分类和版本。",
        tools=[],
        scope_tools=[
            "classify_figure",
            "list_figure_classifications",
            "inspect_figure_classification",
            "list_figures",
        ],
        include_skills=False,
        budget=Budget(max_steps=12, max_model_calls=12, max_tool_calls=24, max_wall_time_s=600),
    )
