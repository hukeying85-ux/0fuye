#!/usr/bin/env python3
"""启动器：python3 console/run.py [--port 17900] [--host 0.0.0.0]"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from console.server import main

if __name__ == "__main__":
    main()
