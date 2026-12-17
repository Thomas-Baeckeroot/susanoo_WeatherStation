#!/bin/bash

PID=$$
timestamp=$(date +"%Y-%m-%d %H:%M:%S,%3N")
# timestamp=$(date +"%Y-%m-%d %H:%M"):xx,xxx
PREFIX="${timestamp} INFO    remove-oldest-captures.sh (${PID})"

# Step 1: the captures folder of this repository, whatever the name of its folder (the MeteoFolder key of the config,
# read by older versions of this script, is no longer needed)
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" &> /dev/null && pwd)
captures_dir="$(dirname "${SCRIPT_DIR}")/captures"
printf -- "%s Script '%s' will remove oldest sub-folder from path '%s'\n" "${PREFIX}" "${0}" "${captures_dir}"
if [ ! -d "${captures_dir}/" ]; then
    printf -- "%s No folder '%s': nothing to remove.\n" "${PREFIX}" "${captures_dir}"
    exit 0
fi

# Step 2: Function to check disk usage (of the disk holding the pictures, maybe not the system's)
check_disk_usage() {
    df -P "${captures_dir}/" | awk 'NR==2 {print $5}' | tr -d '%'
}

# Step 3: Remove oldest folder function
remove_oldest_folder() {
    # Find the oldest folder (3 levels deep), sorted by modification time (ctime)
    # (the '/' also follows a captures folder that is a link, e.g. to another disk)
    oldest_folder=$(find "${captures_dir}/" -mindepth 3 -maxdepth 3 -type d -printf '%T+ %p\n' | sort | head -n 1 | awk '{print $2}')

    if [ -n "${oldest_folder}" ]; then
        printf -- "%s Removing oldest folder: %s\n" "${PREFIX}" "${oldest_folder}"
        rm -rf "${oldest_folder}"
    else
        printf -- "%s No more folders to delete.\n" "${PREFIX}"
        exit 1
    fi
}

# Step 4: Main loop - Check if disk usage exceeds 80%

# In order to adda limit:
# max_iterations=10
# current_iteration=0
while [ "$(check_disk_usage)" -gt 80 ]; do
    # && [ "$current_iteration" -lt "$max_iterations" ]
    printf -- "%s Disk usage is over 80%%. Proceeding to remove the oldest folder.\n" "${PREFIX}"

    # Step 5: Call the function to remove the oldest folder
    remove_oldest_folder

    # Increment the iteration counter
    # current_iteration=$((current_iteration + 1))

    # Pause for a moment before checking again
    sleep 2
done

printf -- "%s Disk usage is now under control.\n" "${PREFIX}"
