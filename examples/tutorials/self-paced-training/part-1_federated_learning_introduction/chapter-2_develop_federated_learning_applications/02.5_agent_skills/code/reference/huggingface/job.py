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

"""Run a two-site FedAvg simulation with the Hugging Face Client API."""

from pathlib import Path

from nvflare.app_opt.pt.recipes.fedavg import FedAvgRecipe
from nvflare.recipe import SimEnv


def main():
    data = Path(__file__).resolve().parent / "data"
    recipe = FedAvgRecipe(
        name="huggingface_fedavg",
        min_clients=2,
        num_rounds=2,
        model={"class_path": "model.TextClassifier", "args": {}},
        train_script="client.py",
        train_args=["--data_root", str(data)],
        key_metric="eval_accuracy",
    )
    recipe.add_server_file("model.py")
    recipe.add_client_file("model.py")
    recipe.add_client_file("train.py")
    run = recipe.execute(SimEnv(num_clients=2, log_config="progress"))
    print("Results at:", run.get_result())


if __name__ == "__main__":
    main()
