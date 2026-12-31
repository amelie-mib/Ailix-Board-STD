"""의료진 067 과 운영콘솔 068 을 합쳐 리비전 머리를 하나로 둔다(12-16)

067(record_questions 답변 열, 의료진)과 068(오류 기록 사본 없음 원인, 운영콘솔)은 둘 다
066 위에 있어 머리가 둘이 된다. 두 리비전은 서로 다른 표를 바꾸므로 순서와 관계없이
적용된다. 이 리비전은 표를 바꾸지 않는다.
12-16 PO: 의료진이 오늘 만드는 리비전은 080 부터.
"""

revision = "080"
down_revision = ("067", "068")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
