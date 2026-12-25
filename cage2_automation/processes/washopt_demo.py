"""WashOpt_demo, round 1 — BlueWasher wash program optimisation.

Generated from protocol_designs/washopt_demo.md (this conversation's output folder).
Plan: research/WashOpt_demo/plan_round1.md.

10 lidded 384-well plates, loosely adherent cells, in Hotel 2 slots 0-9 [given].
Per plate i: baseline image on Squid 1 ("washing_image", project washing_optimization),
run BlueWasher program washopt_r1_p{i}_* (one program per plate [given]), immediate
after-image, then re-lid and store in the fridge [given].
"""
from cage2_automation.processes.basic_process import BasicProcess


class WashOptDemo(BasicProcess):
    def __init__(self):
        super().__init__(num_plates=10, process_name="WashOptDemo", priority=7)

    def init_service_resources(self):
        super().init_service_resources()
        for i, cont in enumerate(self.containers):
            cont.set_start_position(self.hotel2, i)

    def process(self):
        # BlueWasher program list for round 1 (plate i -> program i):
        # P0: lowest-shear decant anchor — does a spin-free decant dry the wells?
        P0 = "washopt_r1_p0_decant_1x"          # .prog: protocol_designs/washopt_r1_p0_decant_1x.prog
        # P1: lightest spin (600 rpm = 19 g outer row), shortest dwell (1 s)
        P1 = "washopt_r1_p1_spin_600_1s"        # .prog: protocol_designs/washopt_r1_p1_spin_600_1s.prog
        # P2: same light force, standard 5 s dwell — the dwell effect at 600 rpm
        P2 = "washopt_r1_p2_spin_600_5s"        # .prog: protocol_designs/washopt_r1_p2_spin_600_5s.prog
        # P3: "light" rung (800 rpm = 32 g), 5 s — parameter_guide live-cell starting point
        P3 = "washopt_r1_p3_spin_800_5s"        # .prog: protocol_designs/washopt_r1_p3_spin_800_5s.prog
        # P4: "regular" rung (1200 rpm = 59 g), 5 s, 1 cycle — first strong force
        P4 = "washopt_r1_p4_spin_1200_5s"       # .prog: protocol_designs/washopt_r1_p4_spin_1200_5s.prog
        # P5: same force, doubled dwell (10 s) — if P4 leaves liquid: force or time?
        P5 = "washopt_r1_p5_spin_1200_10s"      # .prog: protocol_designs/washopt_r1_p5_spin_1200_10s.prog
        # P6: 2 cycles at light force — second 100 uL cycle: retention cost vs dryness gain?
        P6 = "washopt_r1_p6_spin_800_5s_2c"     # .prog: protocol_designs/washopt_r1_p6_spin_800_5s_2c.prog
        # P7: 2 cycles at regular force — the "standard thorough wash" candidate
        P7 = "washopt_r1_p7_spin_1200_5s_2c"    # .prog: protocol_designs/washopt_r1_p7_spin_1200_5s_2c.prog
        # P8: upper bound (1500 rpm = 114 g, below fixed-cell ceiling, avoid >1800 rpm)
        P8 = "washopt_r1_p8_spin_1500_5s"       # .prog: protocol_designs/washopt_r1_p8_spin_1500_5s.prog
        # P9: 3 cycles at the gentlest usable force — can 3 light cycles dry what 1-2 cannot?
        P9 = "washopt_r1_p9_spin_600_5s_3c"     # .prog: protocol_designs/washopt_r1_p9_spin_600_5s_3c.prog

        PROGRAMS = [P0, P1, P2, P3, P4, P5, P6, P7, P8, P9]
        DURS = [60, 60, 90, 90, 90, 120, 120, 150, 90, 180]  # linter suggested_duration_s

        IMAGE_PROTOCOL = "washing_image"        # given by the human
        IMAGE_PROJECT = "washing_optimization"   # given by the human
        IMAGE_DURATION = 45 * 60                # whole-plate Squid acquisition estimate

        cont0 = self.containers[0]
        cont1 = self.containers[1]
        cont2 = self.containers[2]
        cont3 = self.containers[3]
        cont4 = self.containers[4]
        cont5 = self.containers[5]
        cont6 = self.containers[6]
        cont7 = self.containers[7]
        cont8 = self.containers[8]
        cont9 = self.containers[9]
        CONTS = [cont0, cont1, cont2, cont3, cont4, cont5, cont6, cont7, cont8, cont9]

        for i in range(10):
            cont = CONTS[i]
            # 1. baseline image (lidded; barcode read in place for traceability)
            self.robot_arm.move(cont, self.squid1, lidded=True, read_barcode=True)
            self.squid1.run_protocol(
                labware=cont, protocol=IMAGE_PROTOCOL, project=IMAGE_PROJECT,
                duration=IMAGE_DURATION, label=f"before_{cont.name}")
            # 2. wash (wet device: lid off)
            self.robot_arm.move(cont, self.bluewasher, lidded=False)
            self.bluewasher.run_protocol(
                protocol=PROGRAMS[i], labware=cont, duration=DURS[i],
                label=f"wash_{cont.name}")
            # 3. after image, immediately after the wash (direct_after), lidded again
            self.robot_arm.move(cont, self.squid1, lidded=True,
                                relations=[("direct_after", f"wash_{cont.name}", [])])
            self.squid1.run_protocol(
                labware=cont, protocol=IMAGE_PROTOCOL, project=IMAGE_PROJECT,
                duration=IMAGE_DURATION, label=f"after_{cont.name}")
            # 4. re-lid and store in the fridge [given]
            self.robot_arm.move(cont, self.fridge, lidded=True)
