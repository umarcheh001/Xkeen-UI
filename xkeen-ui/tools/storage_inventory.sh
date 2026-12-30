# Общий инвентарь для storage-dashboard и device-locks. Только чтение.
proc_root=${XKEEN_PROC_ROOT:-/proc}
mounts_file=${XKEEN_PROC_MOUNTS_FILE:-$proc_root/mounts}
partitions_file=${XKEEN_PROC_PARTITIONS_FILE:-$proc_root/partitions}
swaps_file=${XKEEN_PROC_SWAPS_FILE:-$proc_root/swaps}

# В /proc/mounts пробелы и обратные косые черты экранированы.
storage_mounts() {
  awk -v dev="$1" -v uuid="$2" '
    $1 == dev || (uuid != "-" && ($1 == "UUID=" uuid || $1 == "/dev/disk/by-uuid/" uuid)) {
      if (seen[$2]++) next
      gsub(/\\040/, " ", $2)
      gsub(/\\134/, "\\", $2)
      print $2
    }
  ' "$mounts_file"
}

# Одна строка на устройство. Метка идёт последней и может содержать пробелы.
storage_inventory() {
  [ -r "$mounts_file" ] || return 1
  [ -r "$partitions_file" ] || partitions_file=/dev/null
  [ -r "$swaps_file" ] || swaps_file=/dev/null
  candidates=$(awk -v partitions="$partitions_file" '
    FILENAME == partitions {
      if ($4 ~ /^(sd[a-z]+[0-9]*|mmcblk[0-9]+(p[0-9]+)?|nvme[0-9]+n[0-9]+(p[0-9]+)?)$/)
        print "/dev/" $4
      next
    }
    $1 ~ /^\/dev\/(sd[a-z]+[0-9]*|mmcblk[0-9]+(p[0-9]+)?|nvme[0-9]+n[0-9]+(p[0-9]+)?)$/ { print $1 }
  ' "$partitions_file" "$mounts_file" "$swaps_file") || return 1

  {
    if command -v blkid >/dev/null 2>&1; then
      for device in $(printf '%s\n' "$candidates" | sort -u); do
        blkid "$device" 2>/dev/null || :
      done
    fi
  } | LC_ALL=C awk -v partitions="$partitions_file" -v mounts="$mounts_file" -v swaps="$swaps_file" '
    function field(key, value) {
      if (!match($0, " " key "=\"[^\"]*\"")) return ""
      return substr($0, RSTART + length(key) + 3, RLENGTH - length(key) - 4)
    }
    function add(dev) {
      if (!seen[dev]++) devices[++count] = dev
    }
    FILENAME == "-" {
      dev = $1
      sub(/:$/, "", dev)
      uuid[dev] = field("UUID")
      label[dev] = field("LABEL")
      # Some on-disk labels end in a partial UTF-8 character (notably swap).
      gsub(/[[:cntrl:]]/, " ", label[dev])
      sub(/([\302-\337]|[\340-\357][\200-\277]?|[\360-\364][\200-\277]?[\200-\277]?)$/, "…", label[dev])
      fs[dev] = field("TYPE")
      if (uuid[dev] != "") {
        source["UUID=" uuid[dev]] = dev
        source["/dev/disk/by-uuid/" uuid[dev]] = dev
      }
      next
    }
    FILENAME == partitions {
      if ($4 ~ /^(sd[a-z]+[0-9]*|mmcblk[0-9]+(p[0-9]+)?|nvme[0-9]+n[0-9]+(p[0-9]+)?)$/) {
        dev = "/dev/" $4
        size[dev] = $3
        add(dev)
      }
      next
    }
    {
      dev = ($1 in source) ? source[$1] : $1
      if (dev ~ /^\/dev\/disk\/by-uuid\//) sub(/^\/dev\/disk\/by-uuid\//, "UUID=", dev)
      if (dev ~ /^UUID=/) uuid[dev] = substr(dev, 6)
      if (dev !~ /^(\/dev\/(sd|mmcblk|nvme|disk\/by-uuid\/)|UUID=)/) next
      add(dev)
      if (FILENAME == mounts) {
        if (!fs[dev]) fs[dev] = $3
      } else if (FILENAME == swaps) {
        active[dev] = 1
        if (!fs[dev]) fs[dev] = "swap"
      }
    }
    END {
      for (i = 1; i <= count; i++) {
        dev = devices[i]
        print dev, size[dev]+0, (fs[dev] ? fs[dev] : "-"), active[dev]+0, (uuid[dev] ? uuid[dev] : "-"), label[dev]
      }
    }
  ' - "$partitions_file" "$mounts_file" "$swaps_file"
}
