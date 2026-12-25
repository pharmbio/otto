"""``cage2_automation`` — the lab the agent works on: Uppsala Cage 2.

What used to be ``lab_adaption/`` at the repository root. It holds the
platform's inventory (``platform_config.yaml``), the hand-written pythonlab
processes the skills cite (``processes/``), and the device glue the agent reads
to find out what the robots really do (``device_wrappers/``,
``worker_adaption.py``). The upstream lab-automation template it came from is
parked here too; Otto imports none of it.

Processes the agent *writes* do not land here: each one belongs to the task that
produced it, under ``outputs/<task>/processes/``.
"""

__author__ = """stefan maak"""
__email__ = "stefanmaak@freenet.de"
__version__ = "0.1.0"
