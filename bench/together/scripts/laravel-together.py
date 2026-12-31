#!/usr/bin/env python3
"""What happens when two Laravel (php artisan) commands run at the same time?

    python3 laravel-together.py --list
    python3 laravel-together.py test-two-folders test-two-folders-postgres --rounds 10
    python3 laravel-together.py --all --json results.jsonl

Installs a new Laravel app with Composer into a new temporary folder and copies it for each round; deletes only that folder.
Needs php (with pdo_sqlite and pdo_pgsql) and composer, and for the PostgreSQL cases initdb, pg_ctl and psql.
Uses the ports 8871 to 8875.
"""
import os
import re

from pairs import A, B, BASE, ENV, HOME, PGPORT, Run, Server, alone, case, change, fresh, get, main, new_db, psql, write

APP, ARTISAN = BASE + "/app", ["php", "artisan"]
ENV.update(COMPOSER_HOME=HOME + "/.composer", COMPOSER_NO_INTERACTION="1", PHP_CLI_SERVER_WORKERS="1")
TEST = '''<?php
namespace Tests\\Feature;
use App\\Models\\Note;
use Illuminate\\Foundation\\Testing\\RefreshDatabase;
use Tests\\TestCase;
class %sTest extends TestCase
{
    use RefreshDatabase;
    public static function numbers(): array { return array_map(fn ($i) => [$i], range(1, %d)); }
    #[\\PHPUnit\\Framework\\Attributes\\DataProvider('numbers')]
    public function test_note(int $i): void
    {
        $this->assertSame(0, Note::count());
        Note::create(['title' => "n$i"]);
        usleep(10000);
        $this->assertSame(["n$i"], Note::pluck('title')->all());
    }
}
'''
TABLE = '''<?php
use Illuminate\\Database\\Migrations\\Migration;
use Illuminate\\Database\\Schema\\Blueprint;
use Illuminate\\Support\\Facades\\Schema;
return new class extends Migration {
    public function up(): void { Schema::create('%s', function (Blueprint $table) { $table->id(); $table->string('title')->nullable(); $table->timestamps(); });%s }
    public function down(): void { Schema::dropIfExists('%s'); }
};
'''


def prepare():
    alone(["composer", "create-project", "--no-progress", "--quiet", "laravel/laravel", APP], limit=900)
    alone("composer require --dev --quiet --no-progress phpunit/phpunit:^13.5 brianium/paratest:^7 -W", APP, limit=900)
    write(APP + "/database/migrations/2026_01_01_000000_create_notes.php", TABLE % ("notes", "", "notes"))
    write(APP + "/app/Models/Note.php", "<?php\nnamespace App\\Models;\nclass Note extends \\Illuminate\\Database\\Eloquent\\Model { protected $guarded = []; }\n")
    write(APP + "/routes/web.php", "<?php\nIlluminate\\Support\\Facades\\Route::get('/who', fn () => basename(base_path()));\n")
    os.unlink(APP + "/tests/Feature/ExampleTest.php")
    os.unlink(APP + "/tests/Unit/ExampleTest.php")
    write(APP + "/tests/Unit/.gitkeep", "")
    alone(ARTISAN + ["migrate"], APP)
    tests(APP, 20)
    alone(ARTISAN + ["test"], APP)
    print("# %s, php %s" % (alone(ARTISAN + ["--version"], APP).out.strip(), alone("php -v").out.split()[1]), flush=True)


def tests(folder, n):
    for name in ("Note", "Memo"):
        write(folder + "/tests/Feature/%sTest.php" % name, TEST % (name, n))


def on_postgres(folder, name=None, test="shop_test"):
    """The usual change for tests on a real server: phpunit.xml names the test database."""
    change(folder + "/phpunit.xml", '<env name="DB_CONNECTION" value="sqlite"/>',
           '<env name="DB_CONNECTION" value="pgsql"/><env name="DB_HOST" value="127.0.0.1"/><env name="DB_PORT" value="%d"/>'
           '<env name="DB_USERNAME" value="u"/><env name="DB_PASSWORD" value=""/>' % PGPORT)
    change(folder + "/phpunit.xml", 'value=":memory:"', 'value="%s"' % test)
    if name:
        change(folder + "/.env", "DB_CONNECTION=sqlite", "DB_CONNECTION=pgsql\nDB_HOST=127.0.0.1\nDB_PORT=%d\nDB_DATABASE=%s\nDB_USERNAME=u\nDB_PASSWORD=" % (PGPORT, name))
        change(folder + "/.env", "CACHE_STORE=database", "CACHE_STORE=file")


def suite(r, folders, *options, n=(20, 21), each=({}, {})):
    for f, k in zip(folders, n):
        tests(f, k)
    if r.damaged:
        change(folders[1] + "/tests/Feature/NoteTest.php", "Note::create(['title' => \"n$i\"]);", "if ($i != 7) Note::create(['title' => \"n$i\"]);")
    r.two(*(Run(ARTISAN + ["test"] + list(options), f, **e) for f, e in zip(folders, each)))
    for run, k in zip(r.runs, n if folders[0] != folders[1] else n[1:] * 2):
        passed = re.search(r"Tests:\s+(\d+) passed \((\d+) assertions\)", run.out) or re.search(r"OK \((\d+) tests, (\d+) assertions\)", run.out)
        r.bad("a run reports success with another number of tests", run.code == 0 and (not passed or passed.groups() != (str(2 * k), str(4 * k))))


@case
def test_two_folders(r):
    """php artisan test in two folders, SQLite in memory as a new app has it"""
    fresh(APP, A, B)
    suite(r, (A, B))


@case
def test_same_folder(r):
    """php artisan test twice in one folder, SQLite in memory"""
    fresh(APP, A)
    suite(r, (A, A))


@case
def test_parallel_same_folder(r):
    """php artisan test --parallel twice in one folder, SQLite in memory"""
    fresh(APP, A)
    suite(r, (A, A), "--parallel", "--processes=2")


@case
def test_two_folders_postgres(r):
    """php artisan test in two folders, RefreshDatabase, the same test database on one PostgreSQL server"""
    fresh(APP, A, B)
    new_db("shop_test")
    for f in (A, B):
        on_postgres(f)
    suite(r, (A, B))


@case
def test_parallel_two_folders_postgres(r):
    """the same with --parallel: the databases are called shop_test_test_1 and _2 in both"""
    fresh(APP, A, B)
    new_db("shop_test", "shop_test_test_1", "shop_test_test_2")
    for f in (A, B):
        on_postgres(f)
    suite(r, (A, B), "--parallel", "--processes=2")


@case
def test_two_folders_postgres_own_names(r):
    """tried as a way out: DB_DATABASE in front of the command, another one for each folder"""
    fresh(APP, A, B)
    new_db("shop_test", "shop_test_a", "shop_test_b")
    for f in (A, B):
        on_postgres(f)
    suite(r, (A, B), each=({"DB_DATABASE": "shop_test_a"}, {"DB_DATABASE": "shop_test_b"}))
    for name in ("shop_test_a", "shop_test_b"):              # (and the variable really won against phpunit.xml)
        r.bad("a run did not use its own database", psql("SELECT count(*) FROM pg_tables WHERE tablename='notes'", name) != "1")


def migrate(r, *options):
    fresh(APP, A, B)
    new_db("shop_dev")
    for f in (A, B):
        on_postgres(f, "shop_dev")
    alone(ARTISAN + ["migrate"], A)
    for f in (A, B):
        write(f + "/database/migrations/2026_02_01_000000_create_tags.php",
              TABLE % ("tags", " usleep(300000); \\Illuminate\\Support\\Facades\\DB::table('tags')->insert(['title' => 'first']);", "tags"))
    second = A if options else B                              # (--isolated needs a cache that both see: with files, the same folder)
    r.two(Run(ARTISAN + ["migrate"] + list(options), A), Run(ARTISAN + ["migrate"] + list(options), second))
    if r.damaged:
        psql("INSERT INTO tags(title) VALUES ('first')", "shop_dev")
    r.bad("the migration did not leave exactly one row", psql("SELECT count(*) FROM tags", "shop_dev", check=False) != "1")
    r.bad("the migration is not recorded once", psql("SELECT count(*) FROM migrations WHERE migration LIKE '%tags'", "shop_dev") != "1")


@case
def migrate_same_database(r):
    """php artisan migrate twice at once on one PostgreSQL database, one new migration"""
    migrate(r)


@case
def migrate_same_database_isolated(r):
    """tried as a way out: --isolated, with the file cache of one folder"""
    migrate(r, "--isolated")


@case
def migrate_same_folder_sqlite(r):
    """php artisan migrate twice at once in one folder with SQLite, one new migration"""
    fresh(APP, A)
    write(A + "/database/migrations/2026_02_01_000000_create_tags.php",
          TABLE % ("tags", " usleep(300000); \\Illuminate\\Support\\Facades\\DB::table('tags')->insert(['title' => 'first']);", "tags"))
    sql = lambda s: alone(["php", "-r", "foreach ((new PDO('sqlite:'.$argv[1]))->query($argv[2]) as $x) echo $x[0];", A + "/database/database.sqlite", s], check=False).out.strip()
    r.two(Run(ARTISAN + ["migrate"], A), Run(ARTISAN + ["migrate"], A))
    if r.damaged:
        sql("INSERT INTO tags(title) VALUES ('first')")
    r.bad("the migration did not leave exactly one row", sql("SELECT count(*) FROM tags") != "1")
    r.bad("the migration is not recorded once", sql("SELECT count(*) FROM migrations WHERE migration LIKE '%tags'") != "1")


def config_cache(r, before):
    """The development database has a row. Does it survive `config:cache` (or optimize) beside or before a test run?"""
    fresh(APP, A)
    sql = lambda s: alone(["php", "-r", "foreach ((new PDO('sqlite:'.$argv[1]))->query($argv[2]) as $x) echo $x[0];", A + "/database/database.sqlite", s]).out.strip()
    sql("INSERT INTO notes(title) VALUES ('precious')")
    tests(A, 20)
    r.two(Run(ARTISAN + ["config:cache"] if before else ARTISAN + ["--version"], A), Run(ARTISAN + ["test"], A), exits=False)
    if r.damaged:
        sql("DELETE FROM notes")
    r.bad("the development database lost its rows", sql("SELECT count(*) FROM notes") != "1")
    r.note("the tests failed", r.runs[1].code != 0)


@case
def test_beside_config_cache(r):
    """php artisan test beside php artisan config:cache in one folder: which database do the tests empty?"""
    config_cache(r, True)


@case
def test_beside_nothing(r):
    """the same without config:cache, for comparison"""
    config_cache(r, False)


def serve(r, *more, folders=(A, B)):
    fresh(APP, *dict.fromkeys(folders))
    servers, ports = [], []
    for f, wait in zip(folders, (0, r.delay)):
        servers.append(Server(ARTISAN + ["serve", "--host=127.0.0.1:8871"] + list(more), f, delay=wait))
        if r.how != "together":                               # control: the first one is gone before the second starts
            ports.append(check_serve(r, servers[-1], f))
            servers.pop().stop()
    ports += [check_serve(r, s, f) for s, f in zip(servers, folders)]
    r.note("the second folder got another port than the first", all(ports) and ports[0] != ports[1])


def check_serve(r, server, folder):
    """The port it prints, after a look at who answers there. (The spoiled round expects somebody else.)"""
    if not server.says(r"Server running on"):
        return r.bad("a server did not start")
    port = re.search(r"Server running on \[?http://127.0.0.1:(\d+)", server.out).group(1)
    who = "nobody" if r.damaged else os.path.basename(folder)
    r.bad("the address on the screen belongs to the other folder", get("http://127.0.0.1:%s/who" % port, 10) != who)
    return port


@case
def serve_two_folders(r):
    """php artisan serve in two folders without --port (Laravel begins at 8000; here at 8871)"""
    serve(r)


@case
def serve_two_folders_port(r):
    """the same with --port=8871 in both"""
    serve(r, "--port=8871")


@case
def serve_same_folder(r):
    """php artisan serve twice in one folder without --port"""
    serve(r, folders=(A, A))


if __name__ == "__main__":
    main(__doc__, step=0.3, prepare=prepare)
