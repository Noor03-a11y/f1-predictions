def score_prediction(picks, finish, config):
    """picks: user's ordered list; finish: actual top-10; config: tournament scoring_config."""
    positions = int(config.get("positions", 10))
    pts_each = int(config.get("position_points", 1))
    bonuses = config.get("bonuses", {}) or {}

    picks = (picks or [])[:positions]
    finish = (finish or [])

    # position points
    score = 0
    for i in range(positions):
        if i < len(finish) and i < len(picks) and picks[i] == finish[i]:
            score += pts_each

    # bonuses (only those the owner enabled)
    if "winner" in bonuses and picks and finish and picks[0] == finish[0]:
        score += int(bonuses["winner"])
    if "podium" in bonuses and len(picks) >= 3 and len(finish) >= 3 and picks[:3] == finish[:3]:
        score += int(bonuses["podium"])
    if "full_house" in bonuses and len(picks) >= positions and len(finish) >= positions \
            and picks[:positions] == finish[:positions]:
        score += int(bonuses["full_house"])

    return score
