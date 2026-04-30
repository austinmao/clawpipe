from clawpipe.models import OutputFormat, StageConfig, StageType
from clawpipe.runner import _inline_budget


class TestInlineLimit:
    def test_inline_limit_field_accepted(self):
        sc = StageConfig(
            name="test",
            type=StageType.SKILL,
            skill="critique",
            inline_limit=150000,
        )
        assert sc.inline_limit == 150000

    def test_inline_limit_default_none(self):
        sc = StageConfig(name="test", type=StageType.SKILL, skill="critique")
        assert sc.inline_limit is None

    def test_output_format_html(self):
        sc = StageConfig(
            name="test",
            type=StageType.SKILL,
            skill="critique",
            output_format=OutputFormat.HTML,
        )
        assert sc.output_format == OutputFormat.HTML

    def test_default_budget_retains_4000_hard_cap(self):
        sc = StageConfig(name="test", type=StageType.SKILL, skill="critique")
        total, per_dep = _inline_budget(sc, 2)
        assert total == 12000
        assert per_dep == 4000

    def test_custom_inline_limit_removes_4000_cap(self):
        sc = StageConfig(
            name="test",
            type=StageType.SKILL,
            skill="critique",
            inline_limit=150000,
        )
        total, per_dep = _inline_budget(sc, 5)
        assert total == 150000
        assert per_dep == 30000

    def test_single_dependency_gets_full_budget(self):
        sc = StageConfig(
            name="test",
            type=StageType.SKILL,
            skill="critique",
            inline_limit=200000,
        )
        _, per_dep = _inline_budget(sc, 1)
        assert per_dep == 200000
