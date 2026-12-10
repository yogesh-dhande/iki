//! The notebook working-table grammar (ADR 0335). Keep decimal literals as text
//! so the server evaluates them with exact rational quantities.

use std::sync::LazyLock;

use serde::{Deserialize, Serialize};

#[derive(Deserialize)]
struct Limits {
    formula: usize,
    name: usize,
    name_start: String,
    name_digits: String,
}

static LIMITS: LazyLock<Limits> = LazyLock::new(|| {
    serde_json::from_str(include_str!(
        "../../../../spec/src/iki_spec/working_limits.json"
    ))
    .unwrap_or_else(|error| unreachable!("invalid working-table limits: {error}"))
});

fn reserved(name: &str) -> bool {
    matches!(
        name,
        "False"
            | "None"
            | "True"
            | "and"
            | "as"
            | "assert"
            | "async"
            | "await"
            | "break"
            | "class"
            | "continue"
            | "def"
            | "del"
            | "elif"
            | "else"
            | "except"
            | "finally"
            | "for"
            | "from"
            | "global"
            | "if"
            | "import"
            | "in"
            | "is"
            | "lambda"
            | "nonlocal"
            | "not"
            | "or"
            | "pass"
            | "raise"
            | "return"
            | "try"
            | "while"
            | "with"
            | "yield"
    )
}

fn name_problem(name: &str) -> Option<String> {
    if name.is_empty() {
        Some("Give it a name.".into())
    } else if name.len() > LIMITS.name {
        Some(format!("Shorten the name to {} characters.", LIMITS.name))
    } else if !valid_name_bytes(name) {
        Some(
            "Use ASCII letters, digits and underscores, starting with a letter or underscore."
                .into(),
        )
    } else if reserved(name) {
        Some(format!(
            "“{name}” is a word formulas keep: choose another name."
        ))
    } else {
        None
    }
}

#[derive(Debug, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
enum Formula<'a> {
    Number {
        value: &'a str,
    },
    Name {
        name: &'a str,
    },
    Field {
        name: &'a str,
        field: &'a str,
    },
    Unary {
        op: char,
        of: Box<Self>,
    },
    Binary {
        op: char,
        left: Box<Self>,
        right: Box<Self>,
    },
    Call {
        name: &'a str,
        args: Vec<Self>,
    },
}

#[derive(Debug, Serialize)]
struct Problem {
    message: String,
    at: usize,
}

const UNSUPPORTED: &str = "Use numbers, names, record fields, + − × ÷, sum, mean, sd or round.";

fn problem(at: usize, message: impl Into<String>) -> Problem {
    Problem {
        message: message.into(),
        at,
    }
}

#[derive(Clone, Copy)]
enum Token<'a> {
    Number(&'a str),
    Name(&'a str),
    Op(u8),
    End,
}

fn name_start(c: u8) -> bool {
    LIMITS.name_start.as_bytes().contains(&c)
}

fn name_byte(c: u8) -> bool {
    name_start(c) || LIMITS.name_digits.as_bytes().contains(&c)
}

fn valid_name_bytes(name: &str) -> bool {
    let mut bytes = name.bytes();
    bytes.next().is_some_and(name_start) && bytes.all(name_byte)
}

fn digits(text: &str) -> usize {
    text.bytes().take_while(u8::is_ascii_digit).count()
}

fn number(text: &str, at: usize) -> Result<&str, Problem> {
    let whole = digits(text);
    let mut end = whole;
    if text.as_bytes().get(end) == Some(&b'.') {
        end += 1;
        end += digits(&text[end..]);
    }
    if matches!(text.as_bytes().get(end), Some(b'e' | b'E')) {
        let start = end + 1;
        end = start;
        if matches!(text.as_bytes().get(end), Some(b'+' | b'-')) {
            end += 1;
        }
        let count = digits(&text[end..]);
        if count == 0 {
            return Err(problem(at, "Use a decimal number."));
        }
        end += count;
        if !text[start..end]
            .parse::<i32>()
            .is_ok_and(|n| n.unsigned_abs() <= 308)
        {
            return Err(problem(at, "The number exceeds its numeric range."));
        }
    } else if end == whole
        && whole > 1
        && text.starts_with('0')
        && text[..whole].bytes().any(|c| c != b'0')
    {
        return Err(problem(
            at,
            "Remove the leading zeroes from the whole number.",
        ));
    }
    if text
        .as_bytes()
        .get(end)
        .is_some_and(|&c| name_byte(c) || c == b'.')
    {
        return Err(problem(at, "Use a decimal number."));
    }
    Ok(&text[..end])
}

struct Parser<'a> {
    tokens: Vec<(usize, Token<'a>)>,
    next: usize,
    end: usize,
}

impl<'a> Parser<'a> {
    fn new(text: &'a str) -> Result<Self, Problem> {
        if let Some((at, c)) = text
            .char_indices()
            .find(|&(_, c)| !c.is_ascii() || matches!(c, '\n' | '\r' | '#' | '\\'))
        {
            let message = match c {
                '×' => "Type * for ×.",
                '÷' => "Type / for ÷.",
                '−' => "Type - for −.",
                _ => "Use one line of plain arithmetic.",
            };
            return Err(problem(at, message));
        }
        if text.len() > LIMITS.formula {
            return Err(problem(
                LIMITS.formula,
                format!("Shorten the formula to {} characters.", LIMITS.formula),
            ));
        }
        let mut tokens = Vec::new();
        let mut at = 0;
        while let Some(&c) = text.as_bytes().get(at) {
            let rest = &text[at..];
            let (token, length) = match c {
                b' ' | b'\t' | 0x0c => {
                    at += 1;
                    continue;
                }
                c if c.is_ascii_digit()
                    || (c == b'.' && rest.as_bytes().get(1).is_some_and(u8::is_ascii_digit)) =>
                {
                    let raw = number(rest, at)?;
                    (Token::Number(raw), raw.len())
                }
                c if name_start(c) => {
                    let length = rest.bytes().take_while(|&c| name_byte(c)).count();
                    let name = &rest[..length];
                    if matches!(name, "True" | "False" | "None") {
                        return Err(problem(at, "Use a decimal number."));
                    }
                    if let Some(message) = name_problem(name) {
                        return Err(problem(at, message));
                    }
                    (Token::Name(name), length)
                }
                b'*' if rest.starts_with("**") => return Err(problem(at, UNSUPPORTED)),
                b'/' if rest.starts_with("//") => return Err(problem(at, UNSUPPORTED)),
                b'+' | b'-' | b'*' | b'/' | b'(' | b')' | b',' | b'.' => (Token::Op(c), 1),
                _ => return Err(problem(at, UNSUPPORTED)),
            };
            tokens.push((at, token));
            at += length;
        }
        Ok(Self {
            tokens,
            next: 0,
            end: text.len(),
        })
    }

    fn peek(&self) -> (usize, Token<'a>) {
        self.tokens
            .get(self.next)
            .copied()
            .unwrap_or((self.end, Token::End))
    }

    fn take(&mut self) -> (usize, Token<'a>) {
        let item = self.peek();
        self.next += 1;
        item
    }

    fn consume(&mut self, op: u8) -> bool {
        if matches!(self.peek().1, Token::Op(found) if found == op) {
            self.take();
            true
        } else {
            false
        }
    }

    fn expression(&mut self, precedence: u8) -> Result<Formula<'a>, Problem> {
        let mut left = self.unary()?;
        while let (_, Token::Op(op @ (b'+' | b'-' | b'*' | b'/'))) = self.peek() {
            let rank = u8::from(matches!(op, b'*' | b'/'));
            if rank < precedence {
                break;
            }
            self.take();
            let right = self.expression(rank + 1)?;
            left = Formula::Binary {
                op: char::from(op),
                left: Box::new(left),
                right: Box::new(right),
            };
        }
        Ok(left)
    }

    fn unary(&mut self) -> Result<Formula<'a>, Problem> {
        if let (_, Token::Op(op @ (b'+' | b'-'))) = self.peek() {
            self.take();
            return Ok(Formula::Unary {
                op: char::from(op),
                of: Box::new(self.unary()?),
            });
        }
        self.primary()
    }

    fn primary(&mut self) -> Result<Formula<'a>, Problem> {
        let (at, token) = self.take();
        let node = match token {
            Token::Number(value) => Formula::Number { value },
            Token::Name(name) => Formula::Name { name },
            Token::Op(b'(') => {
                let inner = self.expression(0)?;
                if !self.consume(b')') {
                    return Err(problem(self.peek().0, "Close the bracket."));
                }
                inner
            }
            Token::End => return Err(problem(at, "The formula ends too soon.")),
            Token::Op(b')') => {
                return Err(problem(
                    at,
                    "There’s a closing bracket without an opening one.",
                ));
            }
            Token::Op(_) => return Err(problem(at, UNSUPPORTED)),
        };
        if self.consume(b'.') {
            let Formula::Name { name } = node else {
                return Err(problem(at, UNSUPPORTED));
            };
            let (at, token) = self.take();
            let Token::Name(field) = token else {
                return Err(problem(at, "Name the record’s field after the dot."));
            };
            Ok(Formula::Field { name, field })
        } else if self.consume(b'(') {
            let Formula::Name { name } = node else {
                return Err(problem(at, UNSUPPORTED));
            };
            self.call(name, at)
        } else {
            Ok(node)
        }
    }

    fn call(&mut self, name: &'a str, at: usize) -> Result<Formula<'a>, Problem> {
        let (min, max, arity) = match name {
            "sum" => (1, usize::MAX, "sum takes one or more values."),
            "mean" => (1, usize::MAX, "mean takes one or more values."),
            "sd" => (2, usize::MAX, "sd takes two or more values."),
            "round" => (
                1,
                2,
                "round takes a value and an optional number of places.",
            ),
            _ => {
                return Err(problem(
                    at,
                    format!("There’s no function “{name}”. {UNSUPPORTED}"),
                ));
            }
        };
        let mut args = Vec::new();
        while !self.consume(b')') {
            args.push(self.expression(0)?);
            if !self.consume(b',') {
                if self.consume(b')') {
                    break;
                }
                let (at, token) = self.peek();
                let message = if matches!(token, Token::End) {
                    "Close the bracket."
                } else {
                    "Separate values with commas."
                };
                return Err(problem(at, message));
            }
        }
        if !(min..=max).contains(&args.len()) {
            return Err(problem(at, arity));
        }
        Ok(Formula::Call { name, args })
    }
}

fn parse(text: &str) -> Result<Formula<'_>, Problem> {
    let mut parser = Parser::new(text)?;
    if parser.tokens.is_empty() {
        return Err(problem(0, "Write a formula."));
    }
    let formula = parser.expression(0)?;
    let (at, token) = parser.peek();
    match token {
        Token::End => Ok(formula),
        Token::Op(b')') => Err(problem(
            at,
            "There’s a closing bracket without an opening one.",
        )),
        Token::Op(b',') => Err(problem(
            at,
            "Commas separate a function’s values: sum(a, b).",
        )),
        Token::Op(b'.' | b'(') => Err(problem(at, UNSUPPORTED)),
        _ => Err(problem(at, "Join the values with + − * or /.")),
    }
}

/// Checks names and parses formulas in request order. Errors are per input, with
/// a zero-based character offset for formulas.
#[must_use]
pub fn read_json(bytes: &[u8]) -> Vec<u8> {
    #[derive(Deserialize)]
    struct Request {
        names: Vec<String>,
        formulas: Vec<String>,
    }
    #[derive(Serialize)]
    #[serde(untagged)]
    enum Reading<'a> {
        Parsed { formula: Formula<'a> },
        Invalid { problem: Problem },
    }
    #[derive(Serialize)]
    struct Response<'a> {
        names: Vec<Option<String>>,
        formulas: Vec<Reading<'a>>,
    }
    let request = match serde_json::from_slice::<Request>(bytes) {
        Ok(request) => request,
        Err(error) => return super::failed(&format!("The request isn't one: {error}.")),
    };
    let names: Vec<_> = request
        .names
        .iter()
        .map(|name| name_problem(name))
        .collect();
    let formulas: Vec<_> = request
        .formulas
        .iter()
        .map(|text| match parse(text) {
            Ok(formula) => Reading::Parsed { formula },
            Err(problem) => Reading::Invalid { problem },
        })
        .collect();
    serde_json::to_vec(&Response { names, formulas })
        .unwrap_or_else(|_| super::failed("The formulas couldn't be written out."))
}
