#!/usr/bin/env python3
"""What happens when two Ruby on Rails commands run at the same time?

    python3 rails-together.py --list
    python3 rails-together.py test-two-folders test-two-folders-postgres-first-run --rounds 10
    python3 rails-together.py --all --json results.jsonl

Makes a small Rails app in a new temporary folder and copies it for each round; deletes only that folder. Needs rails with the
gems sqlite3, pg, puma and propshaft, and for the PostgreSQL cases initdb, pg_ctl and psql. Uses the ports 8861 and 8862.
"""
import os
import re
import shutil

from pairs import A, B, BASE, PGPORT, Run, Server, alone, case, change, fresh, get, main, new_db, psql, read, wipe, write

APP, RAILS = BASE + "/app", ["bin/rails"]
SKIP = ("git ci kamal thruster action-mailbox action-mailer action-text action-cable active-storage active-job javascript hotwire jbuilder "
        "system-test solid docker rubocop brakeman bundler-audit bootsnap dev-gems bundle").split()
TEST = '''require "test_helper"
class NoteTest < ActiveSupport::TestCase
  %d.times do |i|
    test "note #{i}" do
      assert_equal 0, Note.count
      Note.create!(title: "n#{i}")
      sleep 0.01
      assert_equal ["n#{i}"], Note.pluck(:title)
    end
  end
end
'''


SLOW = TEST.replace("sleep 0.01", "sleep 0.08")
CLEANS = SLOW.replace("  %d.times", "  self.use_transactional_tests = false\n  setup { Note.delete_all }\n  %d.times")


def prepare():
    alone(["rails", "new", APP] + ["--skip-" + s for s in SKIP], limit=600)
    write(APP + "/Gemfile", 'source "https://rubygems.org"\n' + "".join('gem "%s"\n' % g for g in ("rails", "sqlite3", "pg", "puma", "propshaft")))
    alone("bundle install --local --quiet", APP)
    write(APP + "/db/migrate/20260101000000_create_notes.rb",
          "class CreateNotes < ActiveRecord::Migration[8.1]\n  def change\n    create_table(:notes) { |t| t.string :title }\n  end\nend\n")
    write(APP + "/app/models/note.rb", "class Note < ApplicationRecord\nend\n")
    write(APP + "/config/routes.rb", 'Rails.application.routes.draw do\n  get "who", to: ->(env) { [200, {}, [Rails.root.basename.to_s]] }\nend\n')
    change(APP + "/test/test_helper.rb", "workers: :number_of_processors", "workers: 2")
    tests(APP, 60)
    alone(RAILS + ["db:migrate"], APP)
    alone(RAILS + ["test"], APP)
    print("# rails %s, ruby %s" % (alone("rails -v").out.split()[-1], alone("ruby -v").out.split()[1]), flush=True)


def tests(folder, n, test=TEST):
    write(folder + "/test/models/note_test.rb", test % n)


def on_postgres(folder, name, test=None):
    """What a team's database.yml looks like: one server, names without the folder."""
    write(folder + "/config/database.yml", "".join(
        "%s:\n  adapter: postgresql\n  host: 127.0.0.1\n  port: %d\n  username: u\n  database: %s\n" % (e, PGPORT, d)
        for e, d in (("development", name), ("test", test or "shop_test"))))


def check_tests(r, *expected):
    """Every test ran, once, in the run that owns it."""
    for run, n in zip(r.runs, expected):
        got = re.search(r"(\d+) runs, (\d+) assertions, (\d+) failures, (\d+) errors", run.out)
        r.bad("a run did not finish its tests", not got)
        r.bad("a run reports success with another number of tests", bool(got) and run.code == 0 and got.group(1, 2, 3, 4) != (str(n), str(2 * n), "0", "0"))


def suite(r, folders, n=(60, 61), test=TEST, each=({}, {})):
    for f, k in zip(folders, n):
        tests(f, k, test)
    if r.damaged:
        change(folders[1] + "/test/models/note_test.rb", "assert_equal 0, Note.count", "assert_equal 0, (i == 7 ? 1 : 0)")
    r.two(Run(RAILS + ["test"], folders[0], **each[0]), Run(RAILS + ["test"], folders[1], **each[1]))
    check_tests(r, *(n if folders[0] != folders[1] else n[1:] * 2))


@case
def test_two_folders(r):
    """rails test in two folders, SQLite as a new app has it"""
    fresh(APP, A, B)
    suite(r, (A, B))


@case
def test_same_folder(r):
    """rails test twice in one folder, SQLite, 61 tests in 2 processes"""
    fresh(APP, A)
    suite(r, (A, A))


@case
def test_same_folder_one_process(r):
    """the same with 20 tests: Rails uses one process below 50"""
    fresh(APP, A)
    suite(r, (A, A), (20, 20))


@case
def test_same_folder_write_first(r):
    """the same, with tests that write before they read"""
    fresh(APP, A)
    suite(r, (A, A), test=TEST.replace("assert_equal 0, Note.count", "Note.create!(title: 'x').destroy; assert_equal 0, Note.count"))


@case
def test_same_folder_own_files(r):
    """tried as a way out: the name of the test database from a variable"""
    fresh(APP, A)
    change(A + "/config/database.yml", "storage/test.sqlite3", 'storage/test<%= ENV["RUN"] %>.sqlite3')
    suite(r, (A, A), each=({"RUN": "1"}, {"RUN": "2"}))


def shared(*more):
    """Two folders, one PostgreSQL, and a test database that is ready."""
    fresh(APP, A)
    new_db("shop_test", "shop_test_0", "shop_test_1", "shop_dev", *more)
    on_postgres(A, "shop_dev")
    alone(RAILS + ["db:migrate"], A)
    alone(RAILS + ["db:test:prepare"], A)
    fresh(A, B)                                              # (with A's schema.rb: another one would make B load the schema again)


@case
def test_two_folders_postgres(r):
    """rails test in two folders with the same test database on one PostgreSQL server, 2 processes"""
    shared()
    suite(r, (A, B))


@case
def test_two_folders_postgres_again(r):
    """the same once more, when the databases of the test processes are there already"""
    shared()
    alone(RAILS + ["test"], A)
    suite(r, (A, B))


@case
def test_two_folders_postgres_one_process(r):
    """the same with 20 and 21 tests in one process"""
    shared()
    suite(r, (A, B), (20, 21))


@case
def test_two_folders_postgres_first_run(r):
    """the same, and the test database is still empty"""
    shared()
    new_db("shop_test")
    suite(r, (A, B), (20, 21))


@case
def test_two_folders_postgres_no_transaction(r):
    """the same with tests that clean the table themselves (use_transactional_tests = false, as with DatabaseCleaner and many system tests)"""
    shared()
    suite(r, (A, B), (20, 21), CLEANS)


@case
def test_two_folders_postgres_new_column(r):
    """the same, 8 seconds long, and one branch has a migration more: each run loads its own schema into the shared database"""
    shared("shop_dev_b")
    on_postgres(B, "shop_dev_b")
    write(B + "/db/migrate/20260102000000_add_body.rb", "class AddBody < ActiveRecord::Migration[8.1]\n  def change\n    add_column :notes, :body, :string\n  end\nend\n")
    alone(RAILS + ["db:migrate"], B)
    suite(r, (A, B), (40, 41), SLOW.replace("0.08", "0.2"))


@case
def test_two_folders_postgres_own_names(r):
    """tried as a way out: a test database for each folder"""
    fresh(APP, A, B)
    new_db("shop_test_a", "shop_test_b")
    on_postgres(A, "shop_dev", "shop_test_a")
    on_postgres(B, "shop_dev", "shop_test_b")
    suite(r, (A, B))


BIG = '''class CreateTags < ActiveRecord::Migration[8.1]
  def change
    create_table(:tags) { |t| t.string :name }
    sleep 0.3
    reversible { |d| d.up { execute "INSERT INTO tags(name) VALUES ('first')" } }
  end
end
'''


def migrate(r, folders, tags):
    r.two(Run(RAILS + ["db:migrate"], folders[0]), Run(RAILS + ["db:migrate"], folders[1]))
    if r.damaged:
        tags("INSERT INTO tags(name) VALUES ('first')")
    r.bad("the migration did not leave exactly one row", tags("SELECT count(*) FROM tags") != "1")
    r.bad("schema.rb has no table tags", any('create_table "tags"' not in read(f + "/db/schema.rb") for f in folders))


@case
def migrate_same_database_postgres(r):
    """rails db:migrate twice at once on one PostgreSQL database, one new migration"""
    fresh(APP, A, B)
    new_db("shop_dev")
    for f in (A, B):
        on_postgres(f, "shop_dev")
    alone(RAILS + ["db:migrate"], A)
    for f in (A, B):
        write(f + "/db/migrate/20260103000000_create_tags.rb", BIG)
    migrate(r, (A, B), lambda sql: psql(sql, "shop_dev", check=False))


@case
def migrate_same_folder_sqlite(r):
    """rails db:migrate twice at once in one folder with SQLite"""
    fresh(APP, A)
    write(A + "/db/migrate/20260103000000_create_tags.rb", BIG)
    migrate(r, (A, A), lambda sql: alone(["ruby", "-rsqlite3", "-e", "d = SQLite3::Database.new(ARGV[0]); print d.execute(ARGV[1]).flatten.join",
                                           A + "/storage/development.sqlite3", sql], check=False).out.strip())


@case
def migrate_two_branches_one_database(r):
    """rails db:migrate in two folders with different migrations on one development database"""
    shared()
    for f, name in ((A, "cats"), (B, "dogs")):
        write(f + "/db/migrate/2026020%d000000_create_%s.rb" % (1 + (f == B), name),
              "class Create%s < ActiveRecord::Migration[8.1]\n  def change\n    create_table(:%s) { |t| t.string :name }\n  end\nend\n" % (name.title(), name))
    r.two(Run(RAILS + ["db:migrate"], A), Run(RAILS + ["db:migrate"], B))
    if r.damaged:
        write(A + "/db/schema.rb", read(A + "/db/schema.rb") + '# create_table "dogs"\n')
    for f, other in ((A, "dogs"), (B, "cats")):
        r.bad("a schema.rb has the other branch's table", 'create_table "%s"' % other in read(f + "/db/schema.rb"))


def generate(r, folders):
    later = 1.1 if r.how != "together" else 0            # (one after the other means: not in the same second)
    r.two(Run(RAILS + ["generate", "migration", "CreateCats", "name"], folders[0]), Run(RAILS + ["generate", "migration", "CreateDogs", "name"], folders[1], later))
    if folders[0] != folders[1]:                              # the branches are merged
        for name in os.listdir(folders[1] + "/db/migrate"):
            shutil.copy(folders[1] + "/db/migrate/" + name, folders[0] + "/db/migrate/" + name)
    there = os.listdir(A + "/db/migrate")
    if r.damaged:
        cats, dogs = (next(n for n in there if what in n) for what in ("cats", "dogs"))
        os.rename(A + "/db/migrate/" + dogs, A + "/db/migrate/" + cats[:14] + dogs[14:])
    r.bad("a migration is missing", sum("cats" in n or "dogs" in n for n in there) != 2)
    after = alone(RAILS + ["db:migrate"], A, check=False)
    r.runs.append(after)
    r.bad("db:migrate fails afterwards", bool(after.code))


@case
def generate_same_folder(r):
    """rails generate migration twice at once in one folder, then rails db:migrate"""
    fresh(APP, A)
    generate(r, (A, A))


@case
def generate_two_folders_then_merge(r):
    """rails generate migration in two folders at once, then both files in one folder and rails db:migrate"""
    fresh(APP, A, B)
    generate(r, (A, B))


def servers(r, first, second, ports):
    """Both stay up, and each port is answered by its own folder."""
    cmd = lambda port, more: RAILS + ["server", "-b", "127.0.0.1", "-p", str(port)] + more
    s1 = Server(cmd(ports[0], first[1]), first[0])
    if r.how != "together":                                    # control: the first one is gone before the second starts
        r.bad("the wrong app answers", get("http://127.0.0.1:%d/who" % ports[0]) != os.path.basename(first[0]))
        s1.stop()
    s2 = Server(cmd(ports[1], second[1]), second[0], delay=r.delay)
    r.runs += [Said(s1), Said(s2)]
    for s in (s1, s2) if r.how == "together" else (s2,):
        r.bad("a server did not start", not s.says("Listening on"))
    if r.damaged:
        first, ports = second, (ports[1], ports[1])
        second = (BASE + "/nobody", [])
    for (folder, _), port in ((first, ports[0]), (second, ports[1]))[r.how == "after":]:
        r.bad("the wrong app answers", get("http://127.0.0.1:%d/who" % port, 5) != os.path.basename(folder))


class Said:
    """A server's output where the counting expects a command's."""
    code = 1

    def __init__(self, server):
        self.server = server

    @property
    def out(self):
        try:
            return self.server.out
        except OSError:
            return ""


@case
def server_two_folders_same_port(r):
    """rails server in two folders with the same port (as with the default 3000)"""
    fresh(APP, A, B)
    servers(r, (A, []), (B, []), (8861, 8861))


@case
def server_two_folders_own_ports(r):
    """rails server in two folders, each with a port of its own"""
    fresh(APP, A, B)
    servers(r, (A, []), (B, []), (8861, 8862))


@case
def server_same_folder_own_ports(r):
    """rails server twice in one folder, each with a port of its own"""
    fresh(APP, A)
    servers(r, (A, []), (A, []), (8861, 8862))


@case
def server_same_folder_own_ports_and_pid(r):
    """the same, each with a pid file of its own (--pid)"""
    fresh(APP, A)
    servers(r, (A, ["--pid", "tmp/pids/one.pid"]), (A, ["--pid", "tmp/pids/two.pid"]), (8861, 8862))


if __name__ == "__main__":
    wipe(APP)
    main(__doc__, step=0.4, prepare=prepare)
