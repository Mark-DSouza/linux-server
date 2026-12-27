#!/bin/bash
# cluster.sh <version> <data path>: give this container the <version>/main cluster
# (managed by Ansible, roles/database). Run as root in the db container. Prints
# last what it did: created, adopted, finished or unchanged.
#
# A new container has no config for the cluster on the volume. pg_createcluster
# can't write one for it: it wants the config files in the data directory, where
# Debian never keeps them. So it writes the config for a throwaway cluster, on
# the container's own disk, and the paths in it are then changed. The data on
# the volume is never moved or changed. The config gets its name last, in one
# step: a run that is cut off before that leaves no config, and the next run
# starts over.
#
# Until December 2026 the data was moved to main.adopt meanwhile, and a run that
# was cut off could leave it there. It goes back if main is gone. If there are two
# clusters, only a person can tell which one matters, so nothing is touched.
set -euo pipefail

version=$1
data=$2/$version/main
conf_root=${PG_CLUSTER_CONF_ROOT:-/etc/postgresql}
conf=$conf_root/$version/main
staging=$conf_root.new # next to it, so that a rename is one step
PATH=$PATH:/usr/share/postgresql-common

refuse() {
  echo "$data.adopt exists, and it isn't certain which of these holds your data. Nothing was changed."
  for dir in "$data" "$data.adopt"; do
    if [ ! -e "$dir" ]; then echo "$dir : doesn't exist"; continue; fi
    echo "$dir : $(du -sh "$dir" | cut -f 1)"
    LC_ALL=C "/usr/lib/postgresql/$version/bin/pg_controldata" "$dir" 2>&1 \
      | grep -E 'system identifier|cluster state|Time of latest checkpoint' || echo "not a complete cluster"
  done
  cat <<END
An interrupted rebuild of the container left main.adopt behind. Usually main.adopt has the
original data, and main is a newer cluster with only what was written since. In the container:
  1. systemctl stop postgresql@$version-main
  2. If the data you need is in $data.adopt :
       mv $data $data.other ; mv $data.adopt $data
     If it is in $data :
       mv $data.adopt $data.other
  3. Apply the database role again, and look at your data.
Only then delete $data.other.
END
  exit 1
} >&2

# One run at a time. What this script starts keeps the lock too: when only the
# script is killed, the next run waits for its pg_createcluster to end.
exec 9<"$conf_root"
flock --wait 300 9 || { echo "Another run is still working on the cluster. Apply the role again later." >&2; exit 1; }

done=unchanged
if [ -e "$data.adopt" ] || [ -L "$data.adopt" ]; then
  [ -e "$data.adopt/PG_VERSION" ] || refuse
  # rmdir removes nothing but an empty directory.
  if [ -e "$data" ] || [ -L "$data" ]; then rmdir "$data" 2>/dev/null || refuse; fi
  mv -T "$data.adopt" "$data"
  done=finished
fi

if [ -e "$conf/postgresql.conf" ]; then
  echo "$done"
  exit
fi
rm -rf "$conf"

if [ ! -e "$data/PG_VERSION" ]; then
  pg_createcluster "$version" main
  echo created
  exit
fi

rm -rf "$staging"
mkdir -m 755 "$staging"
export PG_CLUSTER_CONF_ROOT=$staging
pg_createcluster -d "$staging/data" "$version" main
# Tells apt to keep this version's packages. pg_createcluster leaves this and
# the daemon-reload below out when the config isn't in /etc/postgresql.
pg_updateaptconfig
rm -rf "$staging/data"
sed -i "s|$staging/data|$data|; s|$staging/|$conf_root/|" "$staging/$version/main/postgresql.conf"
if grep -rF "$staging" "$staging/$version/main"; then
  echo "The new config still has the paths above" >&2
  exit 1
fi
install -d -o postgres -g postgres "$conf_root/$version"
sync -f "$staging" # the files first, so that a power cut can't leave a config without content
mv -T "$staging/$version/main" "$conf"
rm -rf "$staging"
systemctl daemon-reload
echo adopted
