"""Invoked only after both existing signed stages have been accepted."""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from agronomy.pipeline import prepare
if __name__=='__main__':
 value=prepare(Path(sys.argv[1]));print(value['assessment']['schema'])
