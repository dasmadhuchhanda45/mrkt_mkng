mod strategy;

use std::env;
use std::path::Path;
use std::process::ExitCode;
use strategy::MyStrategy;

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    // `--describe-params`: list the parameters this strategy reads from its
    // params file (`strategy_params` in config.toml), without running a
    // backtest. Add `--json` for a machine-readable list.
    if args.get(1).map(String::as_str) == Some("--describe-params") {
        let strategy = MyStrategy::new();
        if args.get(2).map(String::as_str) == Some("--json") {
            println!("{}", qtrade::describe_params_json(&strategy));
        } else {
            print!("{}", qtrade::describe_params(&strategy));
        }
        return ExitCode::SUCCESS;
    }
    let Some(config_path) = args.get(1) else {
        eprintln!(
            "usage: {} <config-file> | --describe-params [--json]",
            args.first().map(String::as_str).unwrap_or("my-strategy")
        );
        return ExitCode::FAILURE;
    };

    match qtrade::run_backtest(Path::new(config_path), MyStrategy::new()) {
        Ok(_strategy) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}
