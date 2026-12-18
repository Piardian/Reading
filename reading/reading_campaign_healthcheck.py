"""Read-only healthcheck for Reading Frozen Forward Campaign."""
import json
import sys
from pathlib import Path

READING_DIR = Path(__file__).resolve().parent
MANIFEST = Path(r"c:\Users\piard\Desktop\PragmaProject\reports\reading_validation\forward_campaign\reading-oos-campaign-20261208-230434\CAMPAIGN_MANIFEST.json")

from reading_campaign_supervisor import CampaignSupervisor

if __name__ == "__main__":
    sup = CampaignSupervisor(READING_DIR, MANIFEST, READING_DIR / "runtime" / "campaign_supervisor.lock")
    res = sup.verify_frozen_hashes()
    print(json.dumps(res, indent=2))
    sys.exit(0 if res["ok"] else 1)
