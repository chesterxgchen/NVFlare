# Copyright (c) 2023, NVIDIA CORPORATION.  All rights reserved.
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

"""Prepare the same UCI Adult rows as the tabular statistics lesson."""

import argparse
from pathlib import Path

import requests


def prepare_data(data_root_dir):
    for site, filename in (("site-1", "adult.data"), ("site-2", "adult.test")):
        url = f"https://archive.ics.uci.edu/ml/machine-learning-databases/adult/{filename}"
        response = requests.get(url, timeout=60)
        response.raise_for_status()
        folder = Path(data_root_dir) / site
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / "data.csv").open("wb") as out:
            for i, line in enumerate(response.iter_lines()):
                # The manual loader skips this note. Remove it before the skill inspects column counts.
                if site == "site-2" and i == 0 and line.startswith(b"|"):
                    continue
                if line.strip():
                    out.write(line + b"\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--data_root_dir", required=True)
    prepare_data(parser.parse_args().data_root_dir)
