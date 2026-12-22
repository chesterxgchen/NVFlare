# Copyright (c) 2026, NVIDIA CORPORATION.  All rights reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Federate the local Trainer without rewriting its training loop."""

import argparse
from pathlib import Path

from train import make_trainer

import nvflare.client.hf as flare


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data_root", type=Path, required=True)
    args = parser.parse_args()

    flare.init()
    site = flare.get_site_name()
    trainer = make_trainer(args.data_root / site, Path("outputs") / site)
    flare.patch(trainer)

    while flare.is_running():
        # Evaluate the incoming model before taking the local optimizer step.
        trainer.evaluate()
        trainer.train()


if __name__ == "__main__":
    main()
