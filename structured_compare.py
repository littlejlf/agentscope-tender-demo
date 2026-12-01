"""显式进入分组成、MD目录导航及反向检索的AgentScope审查。"""
import asyncio
import sys
from autonomous_compare import build_parser,run

if __name__=='__main__':
    args=build_parser().parse_args()
    args.structured_review=True
    sys.exit(asyncio.run(run(args)))
