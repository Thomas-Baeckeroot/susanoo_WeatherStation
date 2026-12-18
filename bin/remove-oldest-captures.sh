#!/bin/bash

PID=$$
timestamp=$(date +"%Y-%m-%d %H:%M:%S,%3N")
# timestamp=$(date +"%Y-%m-%d %H:%M"):xx,xxx
PREFIX="${timestamp} INFO    remove-oldest-captures.sh (${PID})"
ERROR_PREFIX="${timestamp} ERROR   remove-oldest-captures.sh (${PID})"

# Step 1: the captures folder of this repository, whatever the name of its folder (the MeteoFolder key of the config,
# read by older versions of this script, is no longer needed)
SCRIPT_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" &> /dev/null && pwd)
captures_dir="$(dirname "${SCRIPT_DIR}")/captures"
printf -- "%s Script '%s' will remove oldest sub-folder from path '%s'\n" "${PREFIX}" "${0}" "${captures_dir}"
if [ ! -d "${captures_dir}/" ]; then
    printf -- "%s No folder '%s': nothing to remove.\n" "${PREFIX}" "${captures_dir}"
    exit 0
fi

# Step 2: the disk holding the pictures (maybe not the system's): its capacity (%), used and available space (KB)
disk_usage() {
    df -Pk "${captures_dir}/" | awk 'NR==2 {sub("%", "", $5); print $5, $3, $4}'
}
over_80_percent() {
    read -r capacity used available <<< "$(disk_usage)"
    [ "${capacity}" -gt 80 ]
}

# Step 3: Remove oldest folder function
remove_oldest_folder() {
    # Find the oldest folder (3 levels deep), sorted by modification time (ctime)
    # (the '/' also follows a captures folder that is a link, e.g. to another disk)
    # (the whole path after the time: the folder of the repository may have a space in its name)
    oldest_folder=$(find "${captures_dir}/" -mindepth 3 -maxdepth 3 -type d -printf '%T+ %p\n' | sort | head -n 1 \
        | cut -d ' ' -f 2-)

    if [ -n "${oldest_folder}" ]; then
        printf -- "%s Removing oldest folder: %s\n" "${PREFIX}" "${oldest_folder}"
        rm -rf "${oldest_folder}"
        if [ -e "${oldest_folder}" ]; then
            printf -- "%s Could not remove '%s' (its rights?): stopped.\n" "${ERROR_PREFIX}" "${oldest_folder}"
            exit 1
        fi
    else
        printf -- "%s No more folders to delete.\n" "${PREFIX}"
        exit 1
    fi
}

# Step 4: Main loop - while the disk is more than 80 % full
pictures_checked=false
while over_80_percent; do
    if [ "${pictures_checked}" = false ]; then
        # Only if the pictures can bring the disk under 80 %: else something else fills it, and deleting them all would
        # be in vain (e.g. on a master, whose archive of pictures may share a data volume with other files)
        pictures=$(du -sk "${captures_dir}/" 2> /dev/null | awk '{print $1}')
        excess=$(( used - (used + available) * 80 / 100 ))
        if [ "${pictures:-0}" -lt "${excess}" ]; then
            printf -- "%s The disk of '%s' is %s%% full, but its pictures take only %s MB: deleting them would not" \
                "${ERROR_PREFIX}" "${captures_dir}" "${capacity}" "$(( ${pictures:-0} / 1024 ))"
            printf -- " bring it under 80%%. Nothing deleted: something else fills the disk (database? logs?).\n"
            exit 1
        fi
        pictures_checked=true
    fi
    printf -- "%s Disk usage is over 80%%. Proceeding to remove the oldest folder.\n" "${PREFIX}"
    remove_oldest_folder
    # Pause for a moment before checking again
    sleep 2
done

printf -- "%s Disk usage is now under control.\n" "${PREFIX}"
