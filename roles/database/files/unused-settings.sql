-- What PostgreSQL hasn't taken over from its config files, one line each. Nothing
-- if it uses them all. Read-only. Asked by the role (tasks/settings.yml and the
-- handlers) and by verify.
--   restart|...  a setting that only changes on a restart, or has an invalid value
--   reload|...   a file that changed after the config was last loaded
--   invalid|...  a line of pg_hba.conf that PostgreSQL can't use
with
-- PostgreSQL reads the files again for this view and compares each value with
-- the one in use. The error is empty for a value that a reload can apply.
settings as (
    select 'restart|' || concat_ws(': ', sourcefile || ' line ' || sourceline, name, error) as line
    from pg_file_settings
    where error is not null
),
directory as (
    select regexp_replace(current_setting('config_file'), '[^/]*$', 'conf.d') as path
),
-- The directory's own time covers files that were removed.
files as (
    select unnest(array[
        current_setting('config_file'), current_setting('hba_file'), current_setting('ident_file'),
        current_setting('data_directory') || '/postgresql.auto.conf'
    ]) as path
    union all
    select path from directory
    union all
    select path || '/' || name
    from directory, pg_ls_dir(path, true, false) as name
    where name like '%.conf'
),
-- change is the time of any change to a file, as modification can be set to the
-- past. It is in whole seconds, rounded down, so a change in the same second as
-- the load isn't seen.
changes as (
    select 'reload|' || path || ' changed' as line
    from files, pg_stat_file(path, true)
    where change > pg_conf_load_time()
),
logins as (
    select 'invalid|' || file_name || ' line ' || line_number || ': ' || error as line
    from pg_hba_file_rules
    where error is not null
)
select line from settings
union all select line from logins
union all select line from changes;
