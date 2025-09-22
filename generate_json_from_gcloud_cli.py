#!/usr/bin/env python
import subprocess
import json
import sys
import logging
import time
import os
import hashlib
from pathlib import Path
from typing import List, Optional, Dict, Any, Iterator

# --- Configuration ---
LOG_FORMAT = "%(asctime)s - %(levelname)s - %(message)s"
CACHE_DIR = Path(".gcloud_crawl_cache")
COMMAND_TIMEOUT = 180

# --- Setup ---
logging.basicConfig(level=logging.INFO, format=LOG_FORMAT)
os.makedirs(CACHE_DIR, exist_ok=True)


def get_cache_key(args: List[str]) -> str:
    """Generates a unique hash for a given command and its arguments."""
    return hashlib.md5(" ".join(args).encode()).hexdigest()


def run_gcloud(args: List[str]) -> Optional[str]:
    """
    Run a gcloud command with caching.
    """
    command = ["gcloud"] + args
    cache_file = CACHE_DIR / get_cache_key(command)

    if cache_file.exists():
        logging.debug(f"Cache HIT for: {' '.join(command)}")
        return cache_file.read_text()

    logging.info(
        f"Cache MISS. Running command: {' '.join(command)} "
        f"(this may take up to {COMMAND_TIMEOUT} seconds)"
    )

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            check=True,
            timeout=COMMAND_TIMEOUT,
            env={**os.environ, "CLOUDSDK_CORE_DISABLE_PROMPTS": "1"},
        )
        cache_file.write_text(result.stdout)
        return result.stdout
    except (
        subprocess.TimeoutExpired,
        subprocess.CalledProcessError,
        FileNotFoundError,
    ) as e:
        logging.error(f"Command `{' '.join(command)}` failed: {e}")
        return None


def parse_gcloud_json(raw_output: Optional[str], command_context: str) -> Optional[Any]:
    """
    Parses the first valid JSON object from a string, ignoring any trailing data.
    """
    if not raw_output:
        return None
    raw_output = raw_output.lstrip()
    if not raw_output:
        return None
    try:
        decoder = json.JSONDecoder()
        obj, _ = decoder.raw_decode(raw_output)
        return obj
    except json.JSONDecodeError:
        logging.error(f"Fatal: Could not parse JSON for {command_context}")
        return None


def flatten_command_tree(node: Any) -> Iterator[Dict[str, Any]]:
    """
    Recursively traverses the gcloud command tree and yields every node
    that represents a crawlable command. This is the proven working version.
    """
    if isinstance(node, dict):
        if "path" in node and isinstance(node["path"], list):
            yield node

        if "commands" in node and isinstance(node["commands"], dict):
            for subcommand_node in node["commands"].values():
                yield from flatten_command_tree(subcommand_node)
        # This elif is crucial for correctly starting the recursion
        elif "path" not in node:
            for subcommand_node in node.values():
                yield from flatten_command_tree(subcommand_node)


def process_command_node(
    node: Dict[str, Any], master_flags: Dict[int, Dict[str, Any]]
) -> Dict[str, Any]:
    """
    Processes a single command node from the tree, looking up its flags
    in the master list.
    """
    processed_flags = {}
    flag_indices = node.get("flags", {})
    for flag_name, flag_index in flag_indices.items():
        if isinstance(flag_index, int) and flag_index in master_flags:
            processed_flags[flag_name] = master_flags[flag_index]

    return {
        "is_group": node.get("is_group", False),
        "is_command": not node.get("is_group", True),
        "flags": processed_flags,
        "positionals": node.get("positionals", []),
        "description": node.get("capsule", ""),
        "release": node.get("release", "GA"),
    }


def main() -> None:
    out_file = Path("gcloud_completions.json")
    logging.info("Starting gcloud CLI crawler...")

    # 1. Fetch all metadata in a single call
    logging.info("Fetching master command tree and flag list...")
    raw_json = run_gcloud(["meta", "list-gcloud", "--format=json"])
    gcloud_metadata = parse_gcloud_json(raw_json, "gcloud meta list-gcloud")

    if not gcloud_metadata:
        logging.error("Fatal: Could not retrieve gcloud metadata.")
        sys.exit(1)

    # 2. Extract the master flag list and index it
    if "SERIALIZED_FLAG_LIST" not in gcloud_metadata:
        logging.error("Fatal: 'SERIALIZED_FLAG_LIST' not found in metadata.")
        sys.exit(1)

    master_flags = {
        index: flag_details
        for index, flag_details in enumerate(gcloud_metadata["SERIALIZED_FLAG_LIST"])
    }

    # 3. Use the proven generator to flatten the entire tree at once
    logging.info("Metadata fetched. Flattening command tree...")
    start_time = time.time()

    all_command_nodes = list(flatten_command_tree(gcloud_metadata))

    # 4. Process the flattened list to build the final dictionary
    logging.info(f"Found {len(all_command_nodes)} commands/groups. Linking flags...")
    final_completions = {}
    for node in all_command_nodes:
        if "path" in node:  # Ensure the node is a valid command
            path_str = " ".join(node["path"])
            final_completions[path_str] = process_command_node(node, master_flags)

    end_time = time.time()

    logging.info(f"✅ Processing complete in {end_time - start_time:.2f} seconds.")
    logging.info(f"Final JSON contains {len(final_completions)} entries.")

    with open(out_file, "w") as f:
        json.dump(final_completions, f, indent=2)

    logging.info(f"Output written to {out_file}")


if __name__ == "__main__":
    main()
