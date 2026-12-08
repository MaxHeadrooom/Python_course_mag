"""Повтор замеров этапа А на итоговом коде, без изменения архивных результатов."""

import run_lr3_stage_a

if __name__ == "__main__":
    run_lr3_stage_a.OUT = run_lr3_stage_a.ROOT / "docs/lr3"
    run_lr3_stage_a.main()
